#include "Window.h"

#include "Pieces/Piece.h"
#include "Core/AI/ConnectAI/TCPClient.h"

#include <algorithm>

Window* Window::instance = nullptr;

void Window::Initialize()
{
    hWnd = static_cast<HWND>(window.getNativeHandle());

    // SFML 창의 Win32 WndProc를 서브클래싱해 키보드 메시지를 직접 수신
    instance = this;
    originalWndProc = reinterpret_cast<WNDPROC>(GetWindowLongPtr(hWnd, GWLP_WNDPROC));
    SetWindowLongPtr(hWnd, GWLP_WNDPROC, reinterpret_cast<LONG_PTR>(&Window::WndProc));
}

void Window::Update(float deltaTime)
{
	// 수신 스레드가 큐에 넣은 명령은 게임 객체를 소유한 메인 스레드에서 적용
	TCPClient::GetInstance().RunProcessActions();

    // FPS 측정 및 창 제목 갱신
    float fps = 1.0f / deltaTime;
    const std::string speedSuffix = " - Speed: " + std::to_string(speedMultiplier) + "x";

    if (IsAllGamesOver())
        window.setTitle("Tetris - All games over! Press R to restart" + speedSuffix);

    else
        window.setTitle("Tetris - FPS: " + std::to_string(static_cast<int>(fps)) + speedSuffix);

    // 숫자 키로 지정한 배속을 모든 게임(자동 낙하·소프트 드롭 포함)에 적용
    const float gameDeltaTime = deltaTime * static_cast<float>(speedMultiplier);

    KeyBoardInput(gameDeltaTime);

    for (const auto& game : games)
        game->Update(gameDeltaTime);
}

// 폰트는 프로그램 전체에서 하나만 로드해 모든 Tetris가 공유
// 보드마다 openFromFile()을 호출하면 1000개에서 수백 MB~GB가 중복 할당되어 실패한다.
const sf::Font& Window::GetFont()
{
    static const sf::Font font = []
    {
        sf::Font loadedFont;

        if (!loadedFont.openFromFile("C:/Windows/Fonts/CascadiaCode.ttf"))
            throw std::runtime_error("Failed to load font");

        return loadedFont;
    }();

    return font;
}

LRESULT CALLBACK Window::WndProc(HWND hWnd, UINT msg, WPARAM wParam, LPARAM lParam)
{
    if (!instance)
        return DefWindowProc(hWnd, msg, wParam, lParam);

    switch (msg)
    {
    case WM_KILLFOCUS:
        instance->keyboard.ClearState();
        break;

    case WM_KEYDOWN:
    case WM_SYSKEYDOWN:
        if (!(lParam & 0x40000000) || instance->keyboard.AutorepeatIsEnabled())
            instance->keyboard.OnKeyPressed(static_cast<unsigned char>(wParam));
        break;

    case WM_KEYUP:
    case WM_SYSKEYUP:
        instance->keyboard.OnKeyReleased(static_cast<unsigned char>(wParam));
        break;

    case WM_CHAR:
        instance->keyboard.OnChar(static_cast<unsigned char>(wParam));
        break;
    }

    return CallWindowProc(instance->originalWndProc, hWnd, msg, wParam, lParam);
}

bool Window::Render()
{
    if (!window.isOpen())
        return false;

    while (const std::optional event = window.pollEvent())
    {
        if (event->is<sf::Event::Closed>())
            window.close();
    }

    window.clear();

    for (const auto* renderTarget : renderTargets)
        window.draw(*renderTarget);

    window.display();

	// 이번 프레임에 그릴 객체들을 저장하는 벡터 초기화
    renderTargets.clear();

    return true;
}

void Window::AddRenderTarget(const sf::Drawable& drawable)
{
    renderTargets.push_back(&drawable);
}

std::vector<std::reference_wrapper<Tetris>> Window::CreateTetris(int count)
{
    std::vector<std::reference_wrapper<Tetris>> createdGames;

    if (count <= 0)
        return createdGames;

    // 창 공간을 가장 잘 활용하는 열 개수를 찾음
    // 열 수를 1~N까지 바꿔 보며 보드가 가장 크게 보이는(스케일이 가장 큰) 배치를 선택한다.
    int bestColumns = 1;
    float bestScale = 0.0f;

    for (int columns = 1; columns <= count; ++columns)
    {
        const int rows = (count + columns - 1) / columns;
        const float contentWidth = static_cast<float>(columns * gameAreaPixelWidth + (columns - 1) * horizontalGap + 2 * margin);
        const float contentHeight = static_cast<float>(rows * gameAreaPixelHeight + (rows - 1) * verticalGap + 2 * margin);
        const float scale = std::min(static_cast<float>(width) / contentWidth, static_cast<float>(height) / contentHeight);

		// 현재 열 수에서의 스케일이 이전까지의 최적 스케일보다 크면 최적 배치를 갱신
        if (scale > bestScale)
        {
            bestScale = scale;
            bestColumns = columns;
        }
    }

    // 선택된 배치에 따라 보드를 생성
    createdGames.reserve(count);

    for (int i = 0; i < count; ++i)
    {
		// 현재 보드의 위치 계산
        const int x = margin + (i % bestColumns) * (gameAreaPixelWidth + horizontalGap);
        const int y = margin + (i / bestColumns) * (gameAreaPixelHeight + verticalGap);

        createdGames.push_back(CreateTetris(x, y));
    }

    // 선택된 배치의 전체 보드가 한 창 안에 보이도록 뷰를 조정
    FitGamesToWindow();

    return createdGames;
}

Tetris& Window::CreateTetris(int x, int y)
{
    auto game = std::make_unique<Tetris>(*this, x, y);
    game->Initialize();
    games.push_back(std::move(game));

    return *games.back();
}

void Window::ResetAllGames()
{
	TCPClient::GetInstance().ClearPendingActions();

    for (const auto& game : games)
        game->Reset();

    // 리셋 직전에 큐에 남아 있던 키 입력이 새 게임을 바로 조작하지 않도록 비운다.
    keyboard.Flush();
}

bool Window::IsAllGamesOver() const
{
	// Game이 있고 모든 Game이 Game Over 상태이면 true 반환
    return !games.empty() && std::all_of(games.begin(), games.end(), [](const auto& game) { return game->IsGameOver(); });
}

void Window::FitGamesToWindow()
{
    if (games.empty())
    {
        window.setView(window.getDefaultView());
        renderTargets.reserve(8);
        return;
    }

    float left = static_cast<float>(games.front()->GetStartX());
    float top = static_cast<float>(games.front()->GetStartY());
    float right = left + gameAreaPixelWidth;
    float bottom = top + gameAreaPixelHeight;

    for (const auto& game : games)
    {
        left = std::min(left, static_cast<float>(game->GetStartX()));
        top = std::min(top, static_cast<float>(game->GetStartY()));
        right = std::max(right, static_cast<float>(game->GetStartX()) + gameAreaPixelWidth);
        bottom = std::max(bottom, static_cast<float>(game->GetStartY()) + gameAreaPixelHeight);
    }

    // 여백을 포함한 게임 영역 전체가 창 안에 들어오도록 스케일 계산
    left -= margin;
    top -= margin;
    right += margin;
    bottom += margin;

    const float contentWidth = right - left;
    const float contentHeight = bottom - top;
    const float scale = std::min(static_cast<float>(width) / contentWidth,
                                 static_cast<float>(height) / contentHeight);

    sf::View view;
    view.setCenter({ (left + right) / 2.0f, (top + bottom) / 2.0f });
    view.setSize({ static_cast<float>(width) / scale, static_cast<float>(height) / scale });
    window.setView(view);

    // 보드가 화면에서 이보다 작아지면 읽을 수 없는 HUD/텍스트를 아예 만들지 않는다.
    constexpr float minDetailPixelHeight = 180.0f;
    const bool showDetails = gameAreaPixelHeight * scale >= minDetailPixelHeight;

    for (const auto& game : games)
        game->SetDetailsVisible(showDetails);

    // 매 프레임 clear()되지만 용량은 유지되므로 미리 확보해 재할당을 막는다.
    renderTargets.reserve(games.size() * 3 + 8);
}

void Window::KeyBoardInput(float deltaTime)
{
	if (games.empty())
		return;

	Tetris& activeGame = *games.front();

	// [키보드 조작 비활성화] ↓ 키 소프트 드롭 조작을 사용하지 않음
	/*
	auto currentPiece = activeGame.GetCurrentPiece();

	// 아래쪽 방향키를 누르고 있는지 확인 (소프트 드롭)
	if (!activeGame.IsGameOver() && currentPiece != nullptr && keyboard.IsPressed(VK_DOWN))
		currentPiece->SoftDrop(deltaTime);

	// 키를 뗐을 때 또는 게임이 종료되었을 때 타이머 초기화
	else if (currentPiece != nullptr)
		currentPiece->StopSoftDrop();
	*/

	// 키 입력 처리 (일반 키 이벤트)
	while (const auto currentKey = keyboard.ReadKey())
	{
		if (!currentKey->IsPress())
			continue;

		const unsigned char keyCode = currentKey->GetCode();

		// 모든 게임이 Game Over가 되었을 때 R 키 한 번으로 전체 리셋
		if (keyCode == 'R')
		{
			if (IsAllGamesOver())
				ResetAllGames();

			continue;
		}

		// 숫자 키: 1~9는 전체 게임을 해당 배속으로, 0은 1배속으로 되돌림 (숫자 패드도 지원)
		int pressKey = -1;

		if (keyCode >= '0' && keyCode <= '9')
			pressKey = keyCode - '0';

		else if (keyCode >= VK_NUMPAD0 && keyCode <= VK_NUMPAD9)
			pressKey = keyCode - VK_NUMPAD0;

		if (pressKey >= 0)
		{
			SetSpeedMultiplier(pressKey == 0 ? 1 : pressKey);
			continue;
		}

		// Game Over가 된 게임은 더 이상 조작할 수 없다.
		if (activeGame.IsGameOver())
			continue;

		// [키보드 조작 비활성화] 조각 이동/회전/드롭/홀드 조작을 사용하지 않음
		/*
		// 같은 프레임에 R로 리셋되었을 수 있으므로 이벤트마다 현재 조각을 다시 가져온다.
		auto piece = activeGame.GetCurrentPiece();

		if (piece == nullptr)
			continue;

		switch (currentKey->GetCode())
		{
			case VK_LEFT:
				piece->Move(MoveDirection::Left);
				printf("←\n");
				break;

			case VK_RIGHT:
				piece->Move(MoveDirection::Right);
				printf("→\n");
				break;

			case VK_UP:
				activeGame.HoldPiece();
				printf("Hold\n");
				break;

			case VK_DOWN:
				// 아래쪽 키는 이미 위에서 처리하므로 여기서는 무시
				break;

			case VK_SPACE:
				piece->HardDrop();
				printf("Space\n");
				break;

			// 홀드
			case 'C':
				activeGame.HoldPiece();
				printf("Hold\n");
				break;

            // 반시계 방향 회전
            case 'Z':
                piece->Rotate(false);
                printf("Z\n");
				break;

            // 시계 방향 회전
            case 'X':
                piece->Rotate(true);	
				printf("X\n");
                break;
		}
		*/
	}
}
