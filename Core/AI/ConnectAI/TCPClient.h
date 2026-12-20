#pragma once

#include "Core/GameLoop.h"
#include "Utility/Type.h"

#include <cstdint>
#include <deque>
#include <mutex>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>
#include <winsock2.h>
#include <thread>
#include <atomic>

#undef SendMessage

class Tetris;

// 서버로부터 수신한 명령을 대기하는 구조체
struct WaitActionCommand
{
	SessionID sessionID;
	GameCapacity gameID;
	std::uint64_t generation = 0;
	std::vector<std::string> actionNames;
};

class TCPClient : public GameLoop
{
public:
	static TCPClient& GetInstance();
	~TCPClient();

	TCPClient(const TCPClient&) = delete;
	TCPClient& operator=(const TCPClient&) = delete;

	void Initialize() override;
	void RunProcessActions();													// 서버로부터 수신한 명령을 게임 객체를 소유한 메인 스레드에서 실행하는 메소드
	void ClearPendingActions();													// 서버로부터 수신한 명령 큐를 비우는 메소드
	bool IsConnected() const;													// 서버 연결 결과를 반환하는 메소드

	void SendMessage(const std::string& message) const;							// 서버로 텍스트(JSON) 메시지를 전송하는 메소드
	void SendMessage(const std::vector<uint8_t>& bytes) const;					// 서버로 바이너리(게임 상태) 메시지를 전송하는 메소드

	void StartReceiveThread();													// 서버로부터 메시지 수신 스레드 시작
	void StopReceiveThread();													// 서버로부터 메시지 수신 스레드 중지

	bool IsExecutingActions() const { return isExecutingActions; }				// 서버가 선택한 액션 시퀀스를 실행 중인지 반환

	void SetGames(const std::vector<std::reference_wrapper<Tetris>>& newGames);	// Tetris 객체들을 등록하여 gameID → Tetris* 매핑을 구성하는 메소드

private:
	TCPClient();

	static SessionID GenerateSessionID();					// 클라이언트 세션 ID 생성
	static bool ExtractNumberField(std::string_view message, std::string_view key, std::uint64_t& value);	// JSON에서 숫자/문자열 필드 추출

	std::string GetCheckConnectMessage() const;				// 서버와 연결되었는지 확인하는 메시지를 반환하는 메소드
	bool CheckConnect(std::string_view message) const;		// 서버와 연결되었는지 확인하는 메소드

	void ReceiveLoop();										// 수신 루프
	void AddActions(SessionID commandSessionID, GameCapacity targetGameID, std::uint64_t generation, std::vector<std::string> actionNames);	// 서버로부터 수신한 명령을 대기 큐에 추가하는 메소드
	void ExecuteActions(SessionID commandSessionID, GameCapacity targetGameID, std::uint64_t generation, const std::vector<std::string>& actionNames);	// 서버로부터 수신한 명령을 실제 게임 객체에서 실행하는 메소드
	bool SendAll(const char* data, int size) const;		// size 바이트를 모두 전송할 때까지 반복 (부분 전송/오류 처리)
	void HandleServerMessage(const std::string& message);	// 완성된 서버 JSON 메시지 1개를 처리

	std::uint64_t currentGeneration = 0;				// 마지막으로 받은 StartNextGeneration의 세대 번호 (0이면 아직 세대 정보 없음)

	SOCKET sock = INVALID_SOCKET;

	std::string_view ipAddress = "127.0.0.1";
	int port = 5000;
	bool isConnected = false;

	std::thread receiveThread;
	std::atomic<bool> isReceiving{ false };					// 서버로부터 메시지 수신 스레드 실행 여부
	std::atomic<bool> isExecutingActions{ false };			// 서버가 선택한 액션 시퀀스를 실행 중인지 나타내는 플래그
	std::atomic<bool> generationResetRequested{ false };	// 서버로부터 수신한 명령을 실행하는 동안 세대 전환이 요청되면 true로 설정되어 RunProcessActions()에서 큐를 비우고 모든 게임을 리셋
	std::mutex waitActionsMutex;							// 서버로부터 수신한 명령을 대기하는 큐에 대한 동기화용 뮤텍스
	std::deque<WaitActionCommand> waitActions;				// 서버로부터 수신한 명령을 대기하는 큐
	std::deque<WaitActionCommand> pendingCommands;			// 아직 실행하지 못한 명령 (프레임당 예산만큼만 처리하고 나머지는 다음 프레임으로)

	// 세대 전환 시 1000개 게임을 한 프레임에 몰아 리셋하면 긴 프레임이 생기므로 여러 프레임에 나눠 처리한다.
	std::vector<Tetris*> pendingResetGames;					// 이번 세대 전환에서 리셋할 게임 목록
	std::size_t pendingResetIndex = 0;						// 다음에 리셋할 위치
	bool isResettingGeneration = false;						// 세대 전환 리셋을 진행 중인지 여부

	SessionID sessionID = 0;								// 재접속/다른 클라이언트와 구분하기 위한 세션 ID
	std::size_t gameCount = 0;
	std::unordered_map<GameCapacity, Tetris*> games;		// gameID → 실제 게임 객체
};
