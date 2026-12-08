import json
import os
from queue import Queue
from threading import Thread
from TCPServer import TCPServer
from GameState import GameState, PieceType
from PossiblePlacements import PossiblePlacements
from GameVisualizer import GameVisualizer
from GeneticPolicy import GeneticPolicy

def ServerLoop(dataQueue: Queue):
    """서버 메인 루프 (별도 스레드에서 실행)"""

    while True:
        policiesByGameID = {}
        try:
            server = TCPServer()
            server.Start()
            server.Accept()

            server.gameCount = 0

            while True:
                messageType, message = server.ReceiveMessage()

                if messageType is None:
                    break

                # 현재 받은 MessageType이 게임 상태인 경우
                if messageType == "game_state":
                    state = GameState.FromBytes(message)
                    dataQueue.put({
                        "kind": "state",
                        "state": state,
                        "rawBytes": message,
                        "gameID": state.gameID,
                        "sessionID": server.sessionID,
                    })
                    continue

                # 가능한 배치에서 AI가 선택한 후보만 출력
                if messageType == "possible_placements":
                    placements = PossiblePlacements.FromBytes(message)

                    if placements.placements:
                        gameID = placements.gameID
                        if gameID not in policiesByGameID:
                            modelPath = os.path.join(
                                os.path.dirname(__file__),
                                f"genetic_policy_game_{gameID}.json",
                            )
                            policiesByGameID[gameID] = GeneticPolicy(
                                model_path=modelPath,
                                initial_model_path=GeneticPolicy.MODEL_PATH,
                            )

                        policy = policiesByGameID[gameID]
                        selectedIndex, probabilities = policy.Select(placements.placements)
                        selected = placements.placements[selectedIndex]
                        dataQueue.put({
                            "kind": "selection",
                            "placement": selected,
                            "index": selectedIndex,
                            "gameID": placements.gameID,
                            "sessionID": server.sessionID,
                        })
                        server.SelectPathIndex(selectedIndex, placements.gameID, server.sessionID)

                    continue

                try:
                    request = json.loads(message)

                    # 처음 클라이언트와 연결시 보드 정보를 가져오기 위한 요청 처리
                    if (request.get("Type") == "ConnectionCheck" and request.get("Status") == "Request"):
                        boardWidth = int(request.get("BoardWidth", GameState.BOARD_WIDTH))
                        boardHeight = int(request.get("BoardHeight", GameState.BOARD_HEIGHT))
                        queueSize = int(request.get("QueueSize", GameState.NEXT_PIECE_QUEUE_SIZE))
                        pieceTypeCount = request.get("PieceTypeCount")
                        messageSize = request.get("MessageSize")
                        gameCount = int(request.get("GameCount", 1))
                        server.gameCount = gameCount
                        policiesByGameID = {}
                        gameIDSize = request.get("GameIDSize")

                        # gameID는 세션 안에서 1부터 시작하므로 재접속 시 이전 세션 상태와 구분할 세션 ID를 기억
                        server.sessionID = int(request.get("SessionID", 0))

                        dataQueue.put({"kind": "game_count", "count": gameCount})

                        # Configure가 GAME_ID_SIZE를 덮어쓰기 전에 서버 기본값과 비교한다.
                        expectedGameIDSize = GameState.GAME_ID_SIZE

                        # 클라이언트로 부터 받은 보드 크기, 큐 크기, 메시지 크기 정보로 GameState 클래스 설정 갱신
                        GameState.Configure(
                            boardWidth,
                            boardHeight,
                            queueSize,
                            int(pieceTypeCount) if pieceTypeCount is not None else None,
                            int(gameIDSize) if gameIDSize is not None else None,
                        )
                        PossiblePlacements.Configure()

                        if gameIDSize is not None and int(gameIDSize) != expectedGameIDSize:
                            print(f"[WARN] gameID 크기 불일치! 클라이언트={gameIDSize}, 서버={expectedGameIDSize}")

                        # 서버 내부적으로 설정한 메시지 크기와 클라이언트로부터 가져온 메시지 크기가 다르면 경고 로그 출력
                        if messageSize is not None and int(messageSize) != GameState.MESSAGE_SIZE:
                            print(f"[WARN] 클라이언트로부터 가져온 메시지 크기 불일치! 클라이언트={messageSize}, 서버={GameState.MESSAGE_SIZE}")

                        # 클라이언트에게 connection_check 응답 전송
                        response = {"Type": "ConnectionCheck", "Status": "Response"}
                        server.Send(json.dumps(response, separators=(',', ':')))

                    elif request.get("Type") == "SelectPathIndex":
                        # 서버에서 경로 인덱스를 선택하여 클라이언트에 응답 (클라이언트는 응답을 대기하지 않음)
                        index = request.get("Index", request.get("index"))

                        if index is None and request.get("PathIndex") is not None:
                            index = request.get("PathIndex")

                        gameID = request.get("GameID", request.get("gameID"))
                        sessionID = request.get("SessionID", request.get("sessionID"))

                        server.SelectPathIndex(index, gameID, sessionID)

                        continue

                    else:
                        server.Send(json.dumps({"Error": "InvalidRequest"}))

                except json.JSONDecodeError:
                    server.Send('{"Error":"InvalidJson"}')

        except Exception as e:
            print(f"[ERROR] Server exception: {e}")

        finally:
            for policy in policiesByGameID.values():
                policy.Save()
            try:
                server.Close()
            except Exception:
                pass


dataQueue = Queue()

serverThread = Thread(target=ServerLoop, args=(dataQueue,), daemon=True)
serverThread.start()

visualizer = GameVisualizer(dataQueue)
visualizer.Run()
