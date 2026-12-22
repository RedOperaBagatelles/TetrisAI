#include "TCPClient.h"
#include "Utility/Json.h"
#include "Core/Tetris.h"
#include "Core/PiecesQueue.h"
#include "Core/AI/AIOutput.h"
#include "Core/AI/AIInput.h"

#include <cctype>
#include <algorithm>
#include <iostream>
#include <random>
#include <string>
#include <string_view>
#include <thread>
#include <chrono>
#include <utility>
#include <vector>
#include <memory>

#pragma comment(lib, "ws2_32.lib")
#pragma warning(disable:4996)

TCPClient& TCPClient::GetInstance()
{
	static TCPClient instance;

	return instance;
}

TCPClient::TCPClient() : sessionID(GenerateSessionID())
{
}

SessionID TCPClient::GenerateSessionID()
{
	std::random_device rd;
	std::mt19937_64 rng(rd());
	std::uniform_int_distribution<SessionID> dist(1, 0xFFFFFFFFu);

	return dist(rng);
}

bool TCPClient::ExtractNumberField(std::string_view message, std::string_view key, std::uint64_t& value)
{
	// JSON에서 "key":123 또는 "key":"123" 형태의 숫자 필드를 단순 탐색
	const std::string quotedKey = "\"" + std::string(key) + "\"";
	std::size_t pos = message.find(quotedKey);

	if (pos == std::string_view::npos)
		return false;

	pos = message.find(':', pos + quotedKey.size());

	if (pos == std::string_view::npos)
		return false;

	++pos;

	while (pos < message.size() && std::isspace(static_cast<unsigned char>(message[pos])))
		++pos;

	if (pos >= message.size())
		return false;

	// 값이 따옴표로 감싸져 있을 수도 있음
	if (message[pos] == '"')
		++pos;

	std::size_t tokenEnd = pos;

	// 숫자 또는 문자열로 된 숫자 추출
	if (pos < message.size() && message[pos] == '"')
	{
		while (tokenEnd < message.size() && message[tokenEnd] != '"')
			++tokenEnd;
	}
	else
	{
		while (tokenEnd < message.size() && std::isdigit(static_cast<unsigned char>(message[tokenEnd])))
			++tokenEnd;
	}

	if (tokenEnd <= pos)
		return false;

	try
	{
		value = std::stoull(std::string(message.substr(pos, tokenEnd - pos)));
		return true;
	}
	catch (...)
	{
		return false;
	}
}

TCPClient::~TCPClient()
{
	StopReceiveThread();

	// 소켓이 유효한 경우에만 종료
	if (sock != INVALID_SOCKET)
	{
		closesocket(sock);
		sock = INVALID_SOCKET;
	}

	WSACleanup();
}

void TCPClient::Initialize()
{
	WSADATA wsa;
	WSAStartup(MAKEWORD(2, 2), &wsa);

	// 서버에 연결 될 때 까지 무한 반복
	while (!isConnected)
	{
		// 소켓 생성
		sock = socket(AF_INET, SOCK_STREAM, 0);

		// 소켓 생성 실패 시 오류 메시지 출력 후 재시도
		if (sock == INVALID_SOCKET)
		{
			std::cerr << "Socket creation failed. Retrying in 1 second...\n";
			std::this_thread::sleep_for(std::chrono::seconds(1));
			continue;
		}

		sockaddr_in server{};
		server.sin_family = AF_INET;
		server.sin_port = htons(port);
		server.sin_addr.s_addr = inet_addr(ipAddress.data());

		// 서버에 연결 시도 및 성공 여부 확인
		if (connect(sock, (sockaddr*)&server, sizeof(server)) == SOCKET_ERROR)
		{
			std::cerr << "Connection to server failed. Retrying in 1 second...\n";
			closesocket(sock);
			sock = INVALID_SOCKET;
			std::this_thread::sleep_for(std::chrono::seconds(1));
			continue;
		}

		// 서버와 연결이 되었는지 확인하는 데이터 전송
		std::string message = GetCheckConnectMessage();

		// 작은 메시지를 자주 주고받으므로 Nagle 알고리즘이 패킷 전송을 지연시키지 않도록 한다.
		int noDelay = 1;
		setsockopt(sock, IPPROTO_TCP, TCP_NODELAY, reinterpret_cast<const char*>(&noDelay), sizeof(noDelay));

		// 서버가 잠시 바쁠 때 send()가 메인 스레드를 오래 블로킹하지 않도록 송신 버퍼를 넉넉히 잡는다.
		// 클라이언트는 서버 응답에 대한 반응으로만 전송하므로, 버퍼가 무한정 커지지 않는다.
		int sendBufferSize = 8 << 20;	// 8 MiB
		setsockopt(sock, SOL_SOCKET, SO_SNDBUF, reinterpret_cast<const char*>(&sendBufferSize), sizeof(sendBufferSize));

		SendAll(message.data(), static_cast<int>(message.size()));

		char buffer[1024] = { 0 };

		// 서버로부터 응답 수신
		int received = recv(sock, buffer, sizeof(buffer) - 1, 0);

		if (received > 0)
		{
			// 받은 메시지가 null-terminated 문자열이 되도록 처리
			buffer[received] = '\0';

			const std::string response = buffer;

			// 서버로부터 받은 응답이 연결 확인 메시지인지 확인
			if (CheckConnect(response))
			{
				isConnected = true;
				StartReceiveThread();
				std::cout << "Connected to server successfully!\n";
				break;
			}
		}

		// 서버와 연결이 실패했거나 응답이 올바르지 않은 경우 소켓 종료 후 재시도
		std::cerr << "Failed to receive valid response from server. Retrying in 1 second...\n";
		closesocket(sock);
		sock = INVALID_SOCKET;
		std::this_thread::sleep_for(std::chrono::seconds(1));
	}
}

bool TCPClient::IsConnected() const
{
	return isConnected;
}

void TCPClient::SetGames(const std::vector<std::reference_wrapper<Tetris>>& newGames)
{
	games.clear();
	gameCount = newGames.size();

	for (const auto& ref : newGames)
	{
		Tetris& game = ref.get();
		games[game.GetGameID()] = &game;
	}
}

bool TCPClient::SendAll(const char* data, int size) const
{
	// TCP send()는 요청한 크기보다 적게 보낼 수 있으므로, 모두 전송될 때까지 반복한다.
	int totalSent = 0;

	while (totalSent < size)
	{
		const int sent = send(sock, data + totalSent, size - totalSent, 0);

		if (sent == SOCKET_ERROR || sent <= 0)
			return false;

		totalSent += sent;
	}

	return true;
}

void TCPClient::SendMessage(const std::string& message) const
{
	if (sock == INVALID_SOCKET)
	{
		std::cerr << "Socket is not valid. Cannot send message.\n";
		return;
	}

	if (!SendAll(message.data(), static_cast<int>(message.size())))
		std::cerr << "Failed to send message.\n";
}

void TCPClient::SendMessage(const std::vector<uint8_t>& bytes) const
{
	if (sock == INVALID_SOCKET)
	{
		std::cerr << "Socket is not valid. Cannot send message.\n";
		return;
	}

	if (!SendAll(reinterpret_cast<const char*>(bytes.data()), static_cast<int>(bytes.size())))
		std::cerr << "Failed to send game state message.\n";
}
std::string TCPClient::GetCheckConnectMessage() const
{
	auto root = std::make_unique<Json>();
	root->AddChild(std::make_unique<Json>("Type", "ConnectionCheck"));
	root->AddChild(std::make_unique<Json>("Status", "Request"));

	// GameState.py 와 동기화 검증을 위해 크기 정보를 함께 전송 (보드 크기, 큐 크기, 메시지 크기)
	root->AddChild(std::make_unique<Json>("BoardWidth", std::to_string(Tetris::width)));
	root->AddChild(std::make_unique<Json>("BoardHeight", std::to_string(Tetris::maxHeight)));
	root->AddChild(std::make_unique<Json>("QueueSize", std::to_string(PiecesQueue::queueSize)));
	root->AddChild(std::make_unique<Json>("MessageSize", std::to_string(AIOutput::messageSize)));
	root->AddChild(std::make_unique<Json>("PieceTypeCount", std::to_string(static_cast<unsigned int>(PieceType::Count))));
	root->AddChild(std::make_unique<Json>("GameCount", std::to_string(gameCount)));
	root->AddChild(std::make_unique<Json>("SessionID", std::to_string(sessionID)));
	root->AddChild(std::make_unique<Json>("GameIDSize", std::to_string(gameIDSize)));

	return Json::ToString(root.get());
}

bool TCPClient::CheckConnect(std::string_view message) const
{
	if (message.empty())
		return false;

	const bool hasType = message.find("\"Type\":\"ConnectionCheck\"") != std::string_view::npos ||
						 message.find("\"Type\": \"ConnectionCheck\"") != std::string_view::npos;
	const bool hasStatus = message.find("\"Status\":\"Response\"") != std::string_view::npos ||
						   message.find("\"Status\": \"Response\"") != std::string_view::npos;
	return hasType && hasStatus;
}

void TCPClient::StartReceiveThread()
{
	// 이미 수신 스레드가 실행 중이면 종료
	if (isReceiving)
		return;

	isReceiving = true;
	receiveThread = std::thread(&TCPClient::ReceiveLoop, this);
}

void TCPClient::StopReceiveThread()
{
	// 이미 수신 스레드가 중지되었거나 소켓이 유효하지 않으면 종료
	if (!isReceiving)
		return;

	isReceiving = false;

	if (sock != INVALID_SOCKET)
		shutdown(sock, SD_BOTH);

	// 수신 스레드가 종료될 때까지 대기
	if (receiveThread.joinable())
		receiveThread.join();
}

void TCPClient::HandleServerMessage(const std::string& message)
{
	// Type이 StartNextGeneration인 경우 세대 전환 요청 처리
	if (message.find("\"Type\":\"StartNextGeneration\"") != std::string::npos ||
		message.find("\"Type\": \"StartNextGeneration\"") != std::string::npos)
	{
		std::uint64_t commandSessionID = 0;

		// 세션 ID가 일치하면 세대 레이아웃 갱신 후 모든 게임을 리셋
		if (ExtractNumberField(message, "SessionID", commandSessionID) && commandSessionID == sessionID)
		{
			std::uint64_t generation = 0;
			if (ExtractNumberField(message, "Generation", generation))
				currentGeneration = generation;

			generationResetRequested = true;
		}

		return;
	}

	// Type이 SelectPathIndex인 경우 인덱스 선택 및 액션 시퀀스 실행 처리
	if (message.find("\"Type\":\"SelectPathIndex\"") != std::string::npos || message.find("\"Type\": \"SelectPathIndex\"") != std::string::npos)
	{
		try
		{
			// 간단한 파싱으로 필요한 정보 추출
			size_t statusPos = message.find("\"Status\"");

			if (statusPos == std::string::npos)
				return;

			size_t colonPos = message.find(':', statusPos);

			if (colonPos == std::string::npos)
				return;

			size_t quote1 = message.find('"', colonPos + 1);

			if (quote1 == std::string::npos)
				return;

			size_t quote2 = message.find('"', quote1 + 1);

			if (quote2 == std::string::npos)
				return;

			std::string status = message.substr(quote1 + 1, quote2 - quote1 - 1);

			if (status == "Response")
			{
				// 어떤 세션의 어떤 게임에 대한 명령인지 확인
				std::uint64_t commandSessionID = 0;
				std::uint64_t targetGameID = 0;

				if (!ExtractNumberField(message, "SessionID", commandSessionID) ||
					!ExtractNumberField(message, "GameID", targetGameID))
				{
					std::cerr << "SelectPathIndex response is missing SessionID/GameID. Ignored.\n";
					return;
				}

				// 이전 세대에서 보낸 명령이 뒤늦게 도착하면 무시한다.
				std::uint64_t commandGeneration = 0;
				if (currentGeneration != 0 && ExtractNumberField(message, "Generation", commandGeneration) &&
					commandGeneration < currentGeneration)
					return;

				// Actions 배열 추출
				size_t actionsPos = message.find("\"Actions\"");

				if (actionsPos != std::string::npos)
				{
					size_t arrStart = message.find('[', actionsPos);
					size_t arrEnd = message.find(']', actionsPos);

					if (arrStart != std::string::npos && arrEnd != std::string::npos && arrEnd > arrStart)
					{
						std::string actionsStr = message.substr(arrStart + 1, arrEnd - arrStart - 1);
						std::vector<std::string> actionNames;
						std::string current;

						bool inQuotes = false;

						for (char c : actionsStr)
						{
							if (c == '"')
							{
								inQuotes = !inQuotes;

								if (!inQuotes && !current.empty())
								{
									actionNames.push_back(current);
									current.clear();
								}

								else if (inQuotes)
									current.clear();

								continue;
							}

							if (inQuotes)
								current += c;
						}

						if (!actionNames.empty())
							AddActions(static_cast<SessionID>(commandSessionID), static_cast<GameCapacity>(targetGameID), commandGeneration, std::move(actionNames));
					}
				}
			}
		}

		catch (...)
		{
			// 파싱 실패시 무시
		}

		return;
	}
}

void TCPClient::ReceiveLoop()
{
	// TCP는 스트림이므로 한 번의 recv()에 JSON이 여러 개 붙어 오거나(코얼레싱),
	// 하나의 JSON이 여러 번에 나뉘어 올 수 있다. 누적 버퍼에 모아 완성된 메시지 단위로만 처리한다.
	std::string pending;
	pending.reserve(16384);

	while (isReceiving && sock != INVALID_SOCKET)
	{
		char buffer[8192];
		const int received = recv(sock, buffer, static_cast<int>(sizeof(buffer)), 0);

		if (received <= 0)
		{
			if (isReceiving)
				std::cerr << "Connection lost or failed to receive from server.\n";

			break;
		}

		pending.append(buffer, static_cast<std::size_t>(received));

		// 누적 버퍼에서 완성된 JSON 객체를 순서대로 모두 꺼낸다.
		std::size_t start = 0;

		while (start < pending.size())
		{
			// 공백/개행 건너뛰기
			while (start < pending.size() && std::isspace(static_cast<unsigned char>(pending[start])))
				++start;

			if (start >= pending.size())
				break;

			if (pending[start] != '{')
			{
				// JSON이 아닌 바이트는 건너뛰어 동기화를 맞춘다.
				++start;
				continue;
			}

			int depth = 0;
			bool inString = false;
			bool escaped = false;
			bool complete = false;
			std::size_t end = start;

			for (; end < pending.size(); ++end)
			{
				const char c = pending[end];

				if (inString)
				{
					if (escaped)
						escaped = false;
					else if (c == '\\')
						escaped = true;
					else if (c == '"')
						inString = false;

					continue;
				}

				if (c == '"')
					inString = true;
				else if (c == '{')
					++depth;
				else if (c == '}')
				{
					--depth;

					if (depth == 0)
					{
						++end;
						complete = true;
						break;
					}
				}
			}

			if (!complete)
				break;	// 아직 마지막 메시지가 덜 도착함. 다음 recv()를 기다린다.

			HandleServerMessage(pending.substr(start, end - start));
			start = end;
		}

		if (start > 0)
			pending.erase(0, start);
	}
}
void TCPClient::AddActions(SessionID commandSessionID, GameCapacity targetGameID, std::uint64_t generation, std::vector<std::string> actionNames)
{
	std::lock_guard<std::mutex> lock(waitActionsMutex);
	waitActions.push_back({ commandSessionID, targetGameID, generation, std::move(actionNames) });
}

void TCPClient::RunProcessActions()
{
	// 세대 전환 리셋을 진행 중이면 이번 프레임 분량만 처리한다.
	// 1000개 게임을 한 프레임에 리셋하면 초기 배치 복사/전송이 몰려 수백 ms 프레임이 생긴다.
	// 리셋이 끝나기 전에는 새 세대와 섞일 수 있는 이전 세대 명령을 실행하지 않는다.
	if (isResettingGeneration)
	{
		constexpr std::size_t resetPerFrame = 64;
		std::size_t remaining = pendingResetGames.size() - pendingResetIndex;
		std::size_t count = remaining < resetPerFrame ? remaining : resetPerFrame;
		const std::size_t end = pendingResetIndex + count;

		for (; pendingResetIndex < end; ++pendingResetIndex)
		{
			if (pendingResetGames[pendingResetIndex] != nullptr)
				pendingResetGames[pendingResetIndex]->Reset();
		}

		if (pendingResetIndex >= pendingResetGames.size())
		{
			pendingResetGames.clear();
			pendingResetIndex = 0;
			isResettingGeneration = false;
		}

		return;
	}

	// 세대 전환이 새로 요청되면 대기 큐를 비우고 리셋할 게임 목록만 준비한다.
	// 실제 리셋은 다음 프레임들에서 나눠서 수행한다.
	if (generationResetRequested.exchange(false))
	{
		PiecesQueue::StartNewSequence();
		ClearPendingActions();
		pendingCommands.clear();

		pendingResetGames.clear();
		pendingResetGames.reserve(games.size());

		for (const auto& [gameID, game] : games)
		{
			if (game != nullptr)
				pendingResetGames.push_back(game);
		}

		pendingResetIndex = 0;
		isResettingGeneration = true;
		return;
	}

	// 대기 중인 명령들을 로컬 큐로 옮긴다. (수신 큐는 즉시 잠금 해제)
	{
		std::lock_guard<std::mutex> lock(waitActionsMutex);

		if (pendingCommands.empty())
		{
			pendingCommands.swap(waitActions);
		}
		else
		{
			for (WaitActionCommand& command : waitActions)
				pendingCommands.push_back(std::move(command));

			waitActions.clear();
		}
	}

	// 한 프레임에 모든 명령을 처리하면 서버가 몰아서 보낸 구간에서 긴 프레임이 생기므로,
	// 프레임당 처리량을 제한하고 나머지는 다음 프레임으로 넘긴다.
	constexpr std::size_t commandsPerFrame = 128;
	std::size_t processed = 0;

	while (!pendingCommands.empty() && processed < commandsPerFrame)
	{
		WaitActionCommand command = std::move(pendingCommands.front());
		pendingCommands.pop_front();

		ExecuteActions(command.sessionID, command.gameID, command.generation, command.actionNames);
		++processed;
	}
}

void TCPClient::ClearPendingActions()
{
	std::lock_guard<std::mutex> lock(waitActionsMutex);
	waitActions.clear();
}

void TCPClient::ExecuteActions(SessionID commandSessionID, GameCapacity targetGameID, std::uint64_t generation, const std::vector<std::string>& actionNames)
{
	// 이전 세대에서 온 명령은 무시 (세대 전환 전에 보낸 명령이 뒤늦게 실행되지 않도록)
	if (currentGeneration != 0 && generation != 0 && generation < currentGeneration)
		return;

	// 이전 세션에서 온 명령은 무시 (재접속 후 서버가 오래된 게임을 조작하지 않도록)
	if (commandSessionID != sessionID)
	{
		std::cerr << "Ignoring command from another session. expected=" << sessionID << ", received=" << commandSessionID << "\n";
		return;
	}

	const auto it = games.find(targetGameID);

	if (it == games.end())
	{
		std::cerr << "Ignoring command for unknown gameID=" << targetGameID << "\n";
		return;
	}

	Tetris& target = *it->second;

	// 이미 Game Over가 된 게임은 서버가 보낸 액션을 실행하지 않는다.
	if (target.IsGameOver())
		return;

	AIInput aiInput(target);

	// 액션 시퀀스를 실행하는 동안에는 조각 생성 시점의 상태 전송을 보류
	isExecutingActions = true;

	for (const auto& name : actionNames)
	{
		if (name == "MOVE_LEFT")					aiInput.Action(AIAction::MoveLeft);
		else if (name == "MOVE_RIGHT")				aiInput.Action(AIAction::MoveRight);
		else if (name == "MOVE_DOWN")				aiInput.Action(AIAction::MoveDown);
		else if (name == "ROTATE_CLOCKWISE")		aiInput.Action(AIAction::RotateClockwise);
		else if (name == "ROTATE_COUNTERCLOCKWISE")	aiInput.Action(AIAction::RotateCounterClockwise);
		else if (name == "HARD_DROP")				aiInput.Action(AIAction::HardDrop);
		else if (name == "HOLDING")					aiInput.Action(AIAction::Holding);
		else if (name == "NONE")					aiInput.Action(AIAction::None);
	}

	isExecutingActions = false;

	// 배치가 모두 완료된 후 해당 보드의 상태와 다음 조각의 가능한 배치를 서버로 전송
	target.SendStateAndPlacements();
}
