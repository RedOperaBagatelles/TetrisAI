import socket
import json
from GameState import GameState
from PossiblePlacements import PossiblePlacements


class TCPServer:
    def __init__(self, host="127.0.0.1", port=5000, backlog=1):
        self.host = host            # 서버의 IP 주소
        self.port = port            # 서버의 포트 번호
        self.backlog = backlog      # 동시에 대기 가능한 연결 요청 개수
        self.maxReceiveSize = 4096  # 텍스트(JSON) 메시지 수신 시 한 번에 읽어올 최대 바이트 수
        self.server = None          # 서버 소켓
        self.connectSocket = None   # 클라이언트와 통신할 소켓
        self.address = None         # 연결된 클라이언트 주소
        self.sessionID = None       # 연결된 클라이언트의 세션 ID (핸드셰이크에서 수신)
        self.placementsByGameID = {}    # (sessionID, gameID) → 가장 최근에 수신한 가능한 배치 목록

    # 서버 소켓 생성 및 연결 대기 시작 메소드
    def Start(self):
        # IPv4(AF_INET), TCP(SOCK_STREAM) 소켓 생성
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)

        # 지정한 IP와 포트에 서버 소켓 바인딩
        self.server.bind((self.host, self.port))

        # 클라이언트의 연결 요청을 받을 수 있도록 대기 상태로 전환
        self.server.listen(self.backlog)

        print(f"[Info] 클라이언트 연결 중... ({self.host}:{self.port})")

    # 클라이언트 연결 수락 메소드
    def Accept(self):
        self.connectSocket, self.address = self.server.accept()

        # 새 연결에서는 이전 세션의 게임 상태를 모두 버린다.
        self.sessionID = None
        self.placementsByGameID.clear()

        print(f"[Info] 연결된 클라이언트 주소 : {self.address}")

    # 정확히 size 바이트를 모아서 수신 (TCP는 스트림이라 한 번의 recv로 다 오지 않을 수 있음)
    def ReceiveDataFromClient(self, size):
        buffer = bytearray()

        while len(buffer) < size:
            try:
                # 남은 만큼만 추가로 수신
                chunk = self.connectSocket.recv(size - len(buffer))

            except ConnectionResetError:
                print("[Info] 클라이언트에 의해 연결이 종료되었습니다.")
                return None

            # 빈 데이터는 연결 종료를 의미
            if not chunk:
                return None

            # 들어온 데이터만큼 buffer에 추가 (클라이언트로부터 수신되지 못한 데이터는 다음에 recv에서 수신됨)
            buffer.extend(chunk)

        return bytes(buffer)

    # 클라이언트로부터 메시지 하나를 수신해 (종류, 내용) 튜플로 반환하는 메소드
    def ReceiveMessage(self):
        # 아직 연결된 클라이언트가 없는 경우
        if self.connectSocket is None:
            return None, None

        header = self.ReceiveDataFromClient(1)

        if header is None:
            return None, None

        # Game Over 결과: type(1) + gameID(uint16) + 최종 점수(int32)
        if header[0] == 0x03:
            body = self.ReceiveDataFromClient(6)
            if body is None:
                return None, None
            message = header + body
            gameID = int.from_bytes(message[1:3], 'little')
            finalScore = int.from_bytes(message[3:7], 'little', signed=True)
            return "game_over", (gameID, finalScore)

        # 첫 바이트가 GameState.MESSAGE_TYPE이면 고정 크기 게임 상태 바이너리로 보고 정확히 그 크기만큼 수신
        if header[0] == GameState.MESSAGE_TYPE:
            body = self.ReceiveDataFromClient(GameState.MESSAGE_SIZE - 1)

            # 빈 데이터는 연결 종료를 의미
            if body is None:
                return None, None

            return "game_state", header + body

        # 첫 바이트가 PossiblePlacements.MESSAGE_TYPE이면 가변 크기 배치 메시지로 보고 전체를 수신
        if header[0] == PossiblePlacements.MESSAGE_TYPE:
            message = self.ReceivePossiblePlacements(header)

            if message is None:
                return None, None

            return "possible_placements", message

        # 그 외에는 기존과 동일하게 텍스트(JSON) 메시지로 보고 나머지를 한 번에 수신
        try:
            rest = self.connectSocket.recv(self.maxReceiveSize)

        # 연결이 끊어졌거나 수신에 실패하면 (None, None)을 반환
        except ConnectionResetError:
            print("[ERROR] 클라이언트로부터 연결이 끊어졌습니다.")
            return None, None

        # bytes → 문자열로 변환하여 반환
        try:
            return "text", (header + rest).decode()

        except UnicodeDecodeError:
            print("[ERROR] 텍스트 메시지 디코딩에 실패했습니다.")
            return None, None

    # 배치 메시지는 가변 길이이므로 헤더 → 배치 개수 → 각 배치(액션 개수 → 액션들) 순으로 단계적으로 수신하는 메소드
    def ReceivePossiblePlacements(self, header):
        # 헤더의 나머지 부분 : gameID(GameState.GAME_ID_SIZE) + 현재 조각(x, y, rotation) + 현재 조각 종류(1) + 홀드 조각(1) + 배치 개수(2)
        body = self.ReceiveDataFromClient(PossiblePlacements.HEADER_SIZE - 1)

        # 빈 데이터는 연결 종료를 의미
        if body is None:
            return None

        message = bytearray(header + body)

        # 배치 개수 (리틀엔디안 2바이트, 헤더의 마지막 2바이트)
        placementCount = int.from_bytes(message[-2:], 'little')

        for _ in range(placementCount):
            # 고정 배치 데이터 : 메타데이터 + 배치 후 보드
            placementHeader = self.ReceiveDataFromClient(PossiblePlacements.PLACEMENT_SIZE)

            if placementHeader is None:
                return None

            message.extend(placementHeader)

            # 액션 개수는 배치 메타데이터의 offset 9~10에 위치
            actionCount = int.from_bytes(placementHeader[9:11], 'little')

            # 액션 시퀀스 수신
            actions = self.ReceiveDataFromClient(actionCount)

            if actions is None:
                return None

            message.extend(actions)

        try:
            placements = PossiblePlacements.FromBytes(bytes(message))
            self.placementsByGameID[(self.sessionID, placements.gameID)] = placements

        except Exception as e:
            print(f"[WARN] Failed to parse placements: {e}")

        return bytes(message)

    # 클라이언트에게 문자열 전송 메소드
    def Send(self, message):
        if self.connectSocket is None:
            print("[WARN] 클라이언트가 연결되지 않았습니다. 메시지를 전송할 수 없습니다.")
            return
        
        if isinstance(message, str):
            self.connectSocket.send(message.encode())    # 문자열을 bytes로 변환하여 전송
        elif isinstance(message, bytes):
            self.connectSocket.send(message)
        elif isinstance(message, bytearray):
            self.connectSocket.send(bytes(message))
        else:
            self.connectSocket.send(str(message).encode())

    # 바이트 데이터를 클라이언트에 전송하는 메소드
    def SendBytes(self, data):
        if self.connectSocket is None:
            print("[WARN] 클라이언트가 연결되지 않았습니다. 데이터를 전송할 수 없습니다.")
            return

        if isinstance(data, (bytes, bytearray)):
            self.connectSocket.send(bytes(data))
        else:
            self.connectSocket.send(data)

    # 서버에서 선택한 경로 인덱스를 특정 게임에 응답
    def SelectPathIndex(self, index, gameID=None, sessionID=None):
        def SendError(message):
            response = {
                "Type": "SelectPathIndex",
                "Status": "Error",
                "Message": message,
            }

            if gameID is not None:
                response["GameID"] = str(gameID)

            if sessionID is not None:
                response["SessionID"] = str(sessionID)

            self.Send(json.dumps(response, separators=(',', ':')))

        try:
            idx = int(index)

        # 인덱스가 정수가 아닌 경우
        except Exception:
            SendError("InvalidIndex")
            return

        # 명령에 세션 ID가 있으면 현재 연결과 일치하는지 확인
        requestedSession = None

        if sessionID is not None:
            try:
                requestedSession = int(sessionID)

            except Exception:
                SendError("InvalidSessionID")
                return

            if self.sessionID is not None and requestedSession != self.sessionID:
                SendError("SessionMismatch")
                return

        targetSession = self.sessionID if requestedSession is None else requestedSession

        # gameID가 없으면 세션에 게임이 하나만 있을 때만 대상을 자동 결정
        if gameID is None:
            candidates = [gid for (sid, gid) in self.placementsByGameID if sid == targetSession]

            if len(candidates) != 1:
                SendError("GameIDRequired")
                return

            gameID = candidates[0]

        try:
            gameID = int(gameID)

        except Exception:
            SendError("InvalidGameID")
            return

        placements = self.placementsByGameID.get((targetSession, gameID))

        if placements is None:
            SendError("NoPlacementsForGame")
            return

        # 인덱스가 범위를 벗어난 경우
        if idx < 0 or idx >= len(placements.placements):
            SendError("IndexOutOfRange")
            return

        # 선택된 배치 가져오기
        selected = placements.placements[idx]

        # gameID와 sessionID를 함께 보내 클라이언트가 정확한 보드에만 명령을 적용하도록 함
        response = {
            "Type": "SelectPathIndex",
            "Status": "Response",
            "SessionID": str(targetSession),
            "GameID": str(gameID),
            "Index": idx,
            "X": selected.x,
            "Y": selected.y,
            "Rotation": selected.rotation,
            "ActionCount": len(selected.actions),
            "Actions": [action.name for action in selected.actions]
        }

        self.Send(json.dumps(response, separators=(',', ':')))

    # 클라이언트 및 서버 소켓 종료 메소드
    def Close(self):
        # 클라이언트 연결 종료
        if self.connectSocket:
            self.connectSocket.close()

        # 서버 소켓 종료
        if self.server:
            self.server.close()
