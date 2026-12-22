import json
import random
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
        resultsByGameID = {}
        latestBoardsByGameID = {}
        population = []
        generation = 0
        rng = random.Random()
        currentGeneration = 0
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
                    # 가능한 배치 메시지에는 배치 후 보드가 실리지 않으므로, 게임별 최신 보드를 기억해 두었다가 재구성에 사용한다.
                    latestBoardsByGameID[state.gameID] = state.board
                    dataQueue.put({
                        "kind": "state",
                        "state": state,
                        "rawBytes": message,
                        "gameID": state.gameID,
                        "sessionID": server.sessionID,
                    })
                    continue

                # 현재 받은 MessageType이 게임 종료인 경우
                if messageType == "game_over":
                    gameID, finalScore, lineCount, pieceCount = message
                    
                    # 게임 종료 메시지를 받은 gameID가 policiesByGameID에 존재하지 않으면 경고 로그를 출력하고 무시
                    if gameID not in policiesByGameID:
                        print(f"[WARN] Game Over from unknown gameID={gameID}; ignored")
                        continue
                    
                    # 게임 종료 메시지를 받은 gameID가 이미 resultsByGameID에 존재하면 중복된 게임 종료 메시지로 간주하고 무시
                    if gameID in resultsByGameID:
                        continue

                    resultsByGameID[gameID] = {
                        "score": finalScore,
                        "lines": lineCount,
                        "pieces": pieceCount,
                    }

                    # 모든 게임이 종료되었는지 확인하고, 종료되었다면 챔피언 모델을 저장하고 다음 세대를 시작
                    if server.gameCount > 0 and len(resultsByGameID) == server.gameCount:
                        # 랭킹: 제거한 줄 수 → 배치한 조각 수 → 기존 점수 순 (페널티로 점수가 깎여도 줄 수가 우선)
                        rankedGameIDs = sorted(
                            resultsByGameID,
                            key=lambda id: (
                                resultsByGameID[id]["lines"],
                                resultsByGameID[id]["pieces"],
                                resultsByGameID[id]["score"],
                            ),
                            reverse=True,
                        )[:GeneticPolicy.ELITE_COUNT]
                        elites = [policiesByGameID[gameID].GetGenome()[:] for gameID in rankedGameIDs]
                        bestScore = resultsByGameID[rankedGameIDs[0]]["score"]
                        GeneticPolicy.SaveModel(elites, generation, bestScore)

                        # 다음 세대를 시작하기 위해 세대 수를 증가시키고, 현재 게임 수만큼 인구를 생성
                        generation += 1
                        currentGeneration = generation
                        population = GeneticPolicy.CreatePopulation(elites, generation, rng, server.gameCount)
                        policiesByGameID = {
                            gameID: GeneticPolicy(genome=population[gameID - 1])
                            for gameID in range(1, min(server.gameCount, len(population)) + 1)
                        }
                        
                        eliteSummary = [
                            (rank + 1, gameID, resultsByGameID[gameID]["lines"],
                             resultsByGameID[gameID]["pieces"], resultsByGameID[gameID]["score"])
                            for rank, gameID in enumerate(rankedGameIDs)
                        ]
                        
                        print(f"[GA] Top {len(rankedGameIDs)} (rank, gameID, lines, pieces, score): "
                              f"{eliteSummary}; generation {generation} has {len(population)} genomes.")
                        resultsByGameID = {}
                        
                        # 다음 세대를 시작하도록 클라이언트에게 메시지 전송
                        server.Send(json.dumps({
                            "Type": "StartNextGeneration",
                            "SessionID": str(server.sessionID),
                            "Generation": generation,
                        }, separators=(',', ':')))

                    continue

                # 가능한 배치에서 AI가 선택한 후보만 출력
                if messageType == "possible_placements":
                    placements = message
                    gameID = placements.gameID

                    # 어떤 이유로 선택하지 못하더라도 클라이언트가 응답을 기다리며 멈추지 않도록
                    # 항상 SelectPathIndex 응답을 보낸다. (실패 시 오류 응답)
                    if not placements.placements:
                        server.SelectPathIndex(-1, gameID, server.sessionID, currentGeneration)
                        continue

                    if gameID not in policiesByGameID:
                        print(f"[WARN] No genome assigned to gameID={gameID}; placement ignored")
                        server.SelectPathIndex(-1, gameID, server.sessionID, currentGeneration)
                        continue

                    # 배치 후 보드는 클라이언트가 보내지 않으므로 최신 게임 상태 보드로 특징을 계산한다.
                    boardBefore = latestBoardsByGameID.get(gameID)
                    if boardBefore is None:
                        print(f"[WARN] No board for gameID={gameID}; placement ignored")
                        server.SelectPathIndex(-1, gameID, server.sessionID, currentGeneration)
                        continue

                    policy = policiesByGameID[gameID]
                    selectedIndex, probabilities = policy.Select(placements.placements, boardBefore)
                    selected = placements.placements[selectedIndex]
                    dataQueue.put({
                        "kind": "selection",
                        "placement": selected,
                        "index": selectedIndex,
                        "gameID": placements.gameID,
                        "sessionID": server.sessionID,
                    })
                    server.SelectPathIndex(selectedIndex, placements.gameID, server.sessionID, currentGeneration)

                    continue

                # 현재 받은 MessageType이 게임 상태나 게임 종료가 아닌 경우, JSON 메시지로 처리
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

                        elites, previousGeneration = GeneticPolicy.LoadModel()
                        generation = previousGeneration + 1
                        currentGeneration = generation
                        population = GeneticPolicy.CreatePopulation(elites, generation, rng, gameCount)
                        policiesByGameID = {
                            gameID: GeneticPolicy(genome=population[gameID - 1])
                            for gameID in range(1, min(gameCount, len(population)) + 1)
                        }
                        resultsByGameID = {}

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

                        server.SelectPathIndex(index, gameID, sessionID, currentGeneration)

                        continue

                    else:
                        server.Send(json.dumps({"Error": "InvalidRequest"}))

                except json.JSONDecodeError:
                    server.Send('{"Error":"InvalidJson"}')

        except Exception as e:
            print(f"[ERROR] Server exception: {e}")

        finally:
            try:
                server.Close()
            except Exception:
                pass


dataQueue = Queue()

serverThread = Thread(target=ServerLoop, args=(dataQueue,), daemon=True)
serverThread.start()

visualizer = GameVisualizer(dataQueue)
visualizer.Run()
