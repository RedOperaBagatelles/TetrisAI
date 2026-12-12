#include "Window.h"

#include "Pieces/Piece.h"
#include "Core/AI/ConnectAI/TCPClient.h"

#include <algorithm>
#include <array>
#include <limits>
#include <string>

namespace
{
	// 재사용하는 정점 버퍼에 사각형 하나를 추가한다.
	void AddRect(sf::VertexArray& vertices, float x, float y, float rectWidth, float rectHeight, const sf::Color& color)
	{
		const float right = x + rectWidth;
		const float bottom = y + rectHeight;

		vertices.append(sf::Vertex{ { x, y }, color });
		vertices.append(sf::Vertex{ { x, bottom }, color });
		vertices.append(sf::Vertex{ { right, bottom }, color });
		vertices.append(sf::Vertex{ { x, y }, color });
		vertices.append(sf::Vertex{ { right, bottom }, color });
		vertices.append(sf::Vertex{ { right, y }, color });
	}
}

Window* Window::instance = nullptr;

void Window::Initialize()
{
    hWnd = static_cast<HWND>(window.getNativeHandle());
    gameView = window.getDefaultView();

    // clear()는 메모리를 해제하지 않으므로 그룹 영역 정점 버퍼도 미리 충분한 크기를 확보해 둔다.
    groupVertices.resize(1024);
    groupVertices.clear();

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
        window.setTitle("Tetris - Generation complete, waiting for next generation" + speedSuffix);

    else
        window.setTitle("Tetris - FPS: " + std::to_string(static_cast<int>(fps)) + speedSuffix);

    // 숫자 키로 지정한 배속을 모든 게임(자동 낙하·소프트 드롭 포함)에 적용
    const float gameDeltaTime = deltaTime * static_cast<float>(speedMultiplier);

    KeyBoardInput(gameDeltaTime);

    // 그룹 영역은 게임 보드들보다 먼저 그려야 보드 뒤쪽 배경처럼 보인다.
    UpdateGroupOverlay();

    if (groupVertices.getVertexCount() > 0)
        AddRenderTarget(groupVertices);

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

    // 월드 좌표(게임 보드/그룹 영역)를 먼저 그린 뒤, 화면 좌표로 그룹 범례를 덧그린다.
    window.setView(gameView);

    for (const auto* renderTarget : renderTargets)
        window.draw(*renderTarget);

    if (!groupBounds.empty())
    {
        window.setView(window.getDefaultView());
        DrawGroupOverlayText();
    }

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

    // 그룹 수는 GA 엘리트 수(GeneticPolicy.ELITE_COUNT)를 따르고,
    // 게임 수에 맞춰 그룹당 게임 수를 균등하게 나눈다 (100개 → 20개씩 5그룹, 1000개 → 200개씩 5그룹).
    const int groupCount = std::max(1, std::min(Tetris::groupCount, count));
    const int baseGroupSize = count / groupCount;
    const int extraGames = count % groupCount;
    const int largestGroup = baseGroupSize + (extraGames > 0 ? 1 : 0);

    // 같은 그룹이 화면에서 하나의 직사각형 영역으로 보이도록 그룹별 세로 띠(band)를 만들고,
    // 띠 너비를 1~게임 수까지 바꿔 보며 보드가 가장 크게 보이는 배치를 선택한다.
    int bestBandWidth = 1;
    float bestScale = 0.0f;

    for (int bandWidth = 1; bandWidth <= largestGroup; ++bandWidth)
    {
        const int rows = (largestGroup + bandWidth - 1) / bandWidth;
        const int columns = groupCount * bandWidth;
        const float contentWidth = static_cast<float>(columns * gameAreaPixelWidth + (columns - 1) * horizontalGap + 2 * margin);
        const float contentHeight = static_cast<float>(rows * gameAreaPixelHeight + (rows - 1) * verticalGap + 2 * margin);
        const float scale = std::min(static_cast<float>(width) / contentWidth, static_cast<float>(height) / contentHeight);

        if (scale > bestScale)
        {
            bestScale = scale;
            bestBandWidth = bandWidth;
        }
    }

    // 선택된 배치에 따라 보드를 생성
    createdGames.reserve(count);

    for (int i = 0; i < count; ++i)
    {
        // 앞쪽 그룹부터 1개씩 더 배분해 전체 게임 수를 그룹별로 균등하게 나눈다.
        int groupIndex = 0;
        int indexInGroup = i;

        for (int group = 0; group < groupCount; ++group)
        {
            const int groupSize = baseGroupSize + (group < extraGames ? 1 : 0);

            if (indexInGroup < groupSize)
                break;

            indexInGroup -= groupSize;
            ++groupIndex;
        }

        const int column = groupIndex * bestBandWidth + (indexInGroup % bestBandWidth);
        const int row = indexInGroup / bestBandWidth;

        const int x = margin + column * (gameAreaPixelWidth + horizontalGap);
        const int y = margin + row * (gameAreaPixelHeight + verticalGap);

        Tetris& game = CreateTetris(x, y);
        game.SetGroupID(groupIndex + 1);
        createdGames.push_back(game);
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
        gameView = window.getDefaultView();
        window.setView(gameView);
        gameViewScale = 1.0f;
        showGroupLegend = false;
        groupBounds.clear();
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

    // 각 그룹 영역 위에 제목을 그릴 공간을 화면 상단에 확보한다.
    showGroupLegend = GetGroupCount() > 0;
    constexpr float legendHeight = 28.0f;
    const float reservedLegendHeight = showGroupLegend ? legendHeight : 0.0f;
    const float availableHeight = static_cast<float>(height) - reservedLegendHeight;

    const float scale = std::min(static_cast<float>(width) / contentWidth,
                                 availableHeight / contentHeight);

    sf::View view;
    view.setSize({ static_cast<float>(width) / scale, static_cast<float>(height) / scale });

    // 범례 영역만큼 월드 콘텐츠를 아래로 내려서 겹치지 않게 한다.
    const float centerY = (top + bottom) / 2.0f - (reservedLegendHeight / 2.0f) / scale;
    view.setCenter({ (left + right) / 2.0f, centerY });

    gameView = view;
    gameViewScale = scale;
    window.setView(view);

    // 보드가 화면에서 이보다 작아지면 읽을 수 없는 HUD/텍스트를 아예 만들지 않는다.
    constexpr float minDetailPixelHeight = 180.0f;
    const bool showDetails = gameAreaPixelHeight * scale >= minDetailPixelHeight;

    for (const auto& game : games)
        game->SetDetailsVisible(showDetails);

    // 매 프레임 clear()되지만 용량은 유지되므로 미리 확보해 재할당을 막는다.
    renderTargets.reserve(games.size() * 3 + 8);
}

int Window::GetGroupCount() const
{
    int groupCount = 0;

    for (const auto& game : games)
        groupCount = std::max(groupCount, game->GetGroupID());

    return groupCount;
}

sf::Color Window::GetGroupColor(int groupID)
{
    // 서로 구분하기 쉬운 색상 팔레트 (그룹이 8개를 넘으면 순환)
    static constexpr std::array<sf::Color, 8> colors =
    {
        sf::Color(255, 138, 61),    // orange
        sf::Color(92, 205, 122),    // green
        sf::Color(88, 160, 255),    // blue
        sf::Color(196, 128, 255),   // purple
        sf::Color(255, 208, 80),    // yellow
        sf::Color(255, 102, 138),   // pink
        sf::Color(80, 220, 220),    // cyan
        sf::Color(180, 184, 190),   // gray
    };

    if (groupID <= 0)
        return sf::Color::White;

    return colors[static_cast<std::size_t>(groupID - 1) % colors.size()];
}

void Window::UpdateGroupOverlay()
{
    groupVertices.clear();
    groupBounds.clear();

    const int groupCount = GetGroupCount();

    if (groupCount <= 0)
    {
        groupLegendTexts.clear();
        groupLabelGameCount = 0;
        return;
    }

    // 그룹 수나 게임 수가 바뀔 때만 텍스트 객체/문자열을 다시 만든다.
    if (static_cast<int>(groupLegendTexts.size()) != groupCount || groupLabelGameCount != games.size())
    {
        groupLegendTexts.clear();
        groupLegendTexts.reserve(groupCount);
        groupLabelGameCount = games.size();

        for (int groupID = 1; groupID <= groupCount; ++groupID)
        {
            // 그룹에 실제로 속한 게임들의 gameID 범위를 라벨로 표시한다.
            int firstGame = 0;
            int lastGame = 0;

            for (const auto& game : games)
            {
                if (game->GetGroupID() != groupID)
                    continue;

                const int gameNumber = static_cast<int>(game->GetGameID());

                if (firstGame == 0 || gameNumber < firstGame)
                    firstGame = gameNumber;

                if (gameNumber > lastGame)
                    lastGame = gameNumber;
            }

            auto legend = std::make_unique<sf::Text>(Window::GetFont());
            legend->setCharacterSize(14);
            legend->setFillColor(GetGroupColor(groupID));
            legend->setString(
                "Group " + std::to_string(groupID) +
                " (" + std::to_string(firstGame) + "-" + std::to_string(lastGame) + ")");
            groupLegendTexts.push_back(std::move(legend));
        }
    }

    constexpr float padding = 6.0f;

    // 테두리는 화면 기준 약 2px가 되도록 월드 좌표로 환산한다.
    const float borderThickness = 2.0f / std::max(0.0001f, gameViewScale);

    for (int groupID = 1; groupID <= groupCount; ++groupID)
    {
        GroupBounds bounds;
        bounds.groupID = groupID;
        bounds.left = std::numeric_limits<float>::max();
        bounds.top = std::numeric_limits<float>::max();
        bounds.right = std::numeric_limits<float>::lowest();
        bounds.bottom = std::numeric_limits<float>::lowest();

        for (const auto& game : games)
        {
            if (game->GetGroupID() != groupID)
                continue;

            bounds.left = std::min(bounds.left, static_cast<float>(game->GetStartX()));
            bounds.top = std::min(bounds.top, static_cast<float>(game->GetStartY()));
            bounds.right = std::max(bounds.right, static_cast<float>(game->GetStartX() + gameAreaPixelWidth));
            bounds.bottom = std::max(bounds.bottom, static_cast<float>(game->GetStartY() + gameAreaPixelHeight));
        }

        if (bounds.right < bounds.left)
            continue;

        bounds.left -= padding;
        bounds.top -= padding;
        bounds.right += padding;
        bounds.bottom += padding;
        bounds.color = GetGroupColor(groupID);

        // Unreal Blueprint 주석처럼 옅은 반투명 채움 + 또렷한 테두리를 그린다.
        const sf::Color fillColor(bounds.color.r, bounds.color.g, bounds.color.b, 26);
        const sf::Color borderColor(bounds.color.r, bounds.color.g, bounds.color.b, 180);

        const float rectWidth = bounds.right - bounds.left;
        const float rectHeight = bounds.bottom - bounds.top;

        AddRect(groupVertices, bounds.left, bounds.top, rectWidth, rectHeight, fillColor);
        AddRect(groupVertices, bounds.left, bounds.top, rectWidth, borderThickness, borderColor);
        AddRect(groupVertices, bounds.left, bounds.bottom - borderThickness, rectWidth, borderThickness, borderColor);
        AddRect(groupVertices, bounds.left, bounds.top, borderThickness, rectHeight, borderColor);
        AddRect(groupVertices, bounds.right - borderThickness, bounds.top, borderThickness, rectHeight, borderColor);

        groupBounds.push_back(bounds);
    }
}

void Window::DrawGroupOverlayText()
{
    if (!showGroupLegend || groupBounds.empty())
        return;

    // 월드 좌표를 화면 좌표로 변환 (View가 전체 창을 채우므로 비율만 곱하면 된다)
    const sf::Vector2f viewSize = gameView.getSize();
    const sf::Vector2f viewCenter = gameView.getCenter();
    const float scaleX = static_cast<float>(width) / viewSize.x;

    const auto worldToScreenX = [&](float x)
    {
        return (x - viewCenter.x) * scaleX + static_cast<float>(width) / 2.0f;
    };

    constexpr float legendHeight = 28.0f;
    constexpr float labelY = 6.0f;

    sf::RectangleShape background({ static_cast<float>(width), legendHeight });
    background.setFillColor(sf::Color(12, 12, 15, 220));
    window.draw(background);

    // 각 그룹 영역의 바로 위에 그룹 제목을 붙여, 어떤 보드 묶음인지 바로 알 수 있게 한다.
    for (const GroupBounds& bounds : groupBounds)
    {
        const int textIndex = bounds.groupID - 1;

        if (textIndex < 0 || textIndex >= static_cast<int>(groupLegendTexts.size()))
            continue;

        const float labelX = worldToScreenX(bounds.left + 6.0f);

        sf::RectangleShape swatch({ 12.0f, 12.0f });
        swatch.setPosition({ labelX, labelY + 1.0f });
        swatch.setFillColor(bounds.color);
        window.draw(swatch);

        sf::Text& text = *groupLegendTexts[textIndex];
        text.setPosition({ labelX + 18.0f, labelY - 2.0f });
        window.draw(text);
    }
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
