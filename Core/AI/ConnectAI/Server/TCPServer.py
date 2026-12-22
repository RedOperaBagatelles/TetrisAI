import socket
import json
import struct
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
        self.recvBuffer = bytearray()   # TCP 스트림에서 미리 읽어 둔 바이트 (recv 호출 횟수를 줄임)
        self.recvOffset = 0             # 버퍼에서 아직 처리하지 않은 첫 바이트의 위치 (앞에서부터 지우지 않아 memmove 최소화)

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
        self.recvBuffer.clear()
        self.recvOffset = 0

        print(f"[Info] 연결된 클라이언트 주소 : {self.address}")

    # 버퍼에서 아직 읽지 않은 바이트 수
    def Available(self):
        return len(self.recvBuffer) - self.recvOffset

    # 처리한 바이트가 많아지면 버퍼 앞부분을 잘라낸다. (남은 바이트만 이동하므로 비용이 작다)
    def MaybeCompact(self):
        if self.recvOffset >= 65536:
            del self.recvBuffer[:self.recvOffset]
            self.recvOffset = 0

    # 버퍼에 최소 size 바이트(미처리 기준)가 쌓일 때까지 수신한다.
    def EnsureBuffered(self, size):
        buffer = self.recvBuffer

        while len(buffer) - self.recvOffset < size:
            try:
                chunk = self.connectSocket.recv(65536)

            except ConnectionResetError:
                print("[Info] 클라이언트에 의해 연결이 종료되었습니다.")
                return False

            # 빈 데이터는 연결 종료를 의미
            if not chunk:
                return False

            buffer.extend(chunk)

        return True

    # 정확히 size 바이트를 모아서 수신 (TCP는 스트림이라 한 번의 recv로 다 오지 않을 수 있음)
    def ReceiveDataFromClient(self, size):
        if size <= 0:
            return b""

        if not self.EnsureBuffered(size):
            return None

        start = self.recvOffset
        data = bytes(self.recvBuffer[start:start + size])
        self.recvOffset = start + size
        self.MaybeCompact()
        return data

    # 메시지 헤더 1바이트를 읽는다. 버퍼가 비었으면 정확히 1바이트만 읽어
    # 뒤따르는 텍스트(JSON) 메시지를 과도하게 선점하지 않도록 한다.
    def ReceiveHeaderByte(self):
        if self.recvOffset < len(self.recvBuffer):
            value = self.recvBuffer[self.recvOffset]
            self.recvOffset += 1
            self.MaybeCompact()
            return bytes((value,))

        try:
            chunk = self.connectSocket.recv(1)

        except ConnectionResetError:
            print("[Info] 클라이언트에 의해 연결이 종료되었습니다.")
            return None

        if not chunk:
            return None

        return chunk

    # 클라이언트로부터 메시지 하나를 수신해 (종류, 내용) 튜플로 반환하는 메소드
    def ReceiveMessage(self):
        # 아직 연결된 클라이언트가 없는 경우
        if self.connectSocket is None:
            return None, None

        header = self.ReceiveHeaderByte()

        if header is None:
            return None, None

        # Game Over 결과: type(1) + gameID(uint16) + 최종 점수(int32) + 제거 줄 수(int32) + 배치 조각 수(int32)
        if header[0] == 0x03:
            body = self.ReceiveDataFromClient(14)
            if body is None:
                return None, None
            message = header + body
            gameID = int.from_bytes(message[1:3], 'little')
            finalScore = int.from_bytes(message[3:7], 'little', signed=True)
            lineCount = int.from_bytes(message[7:11], 'little', signed=True)
            pieceCount = int.from_bytes(message[11:15], 'little', signed=True)
            return "game_over", (gameID, finalScore, lineCount, pieceCount)

        # 첫 바이트가 GameState.MESSAGE_TYPE이면 고정 크기 게임 상태 바이너리로 보고 정확히 그 크기만큼 수신
        if header[0] == GameState.MESSAGE_TYPE:
            body = self.ReceiveDataFromClient(GameState.MESSAGE_SIZE - 1)

            # 빈 데이터는 연결 종료를 의미
            if body is None:
                return None, None

            return "game_state", header + body

        # 첫 바이트가 PossiblePlacements.MESSAGE_TYPE이면 가변 크기 배치 메시지로 보고 전체를 수신
        if header[0] == PossiblePlacements.MESSAGE_TYPE:
            placements = self.ReceivePossiblePlacements(header)

            if placements is None:
                return None, None

            return "possible_placements", placements

        # 그 외에는 기존과 동일하게 텍스트(JSON) 메시지로 보고 나머지를 한 번에 수신
        # (헤더 1바이트를 정확히 읽었으므로 버퍼에는 이 메시지의 나머지가 있거나 비어 있다)
        if self.recvOffset < len(self.recvBuffer):
            rest = bytes(self.recvBuffer[self.recvOffset:])
            self.recvOffset = len(self.recvBuffer)
            self.MaybeCompact()

        else:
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

    # 배치 메시지는 가변 길이이므로 버퍼에서 배치 개수 → 각 배치(액션 개수) 순으로 길이를 계산한 뒤
    # 메시지를 복사하지 않고 수신 버퍼에서 바로 파싱한다.
    def ReceivePossiblePlacements(self, header):
        # 헤더의 나머지 부분 : gameID(2) + 현재 조각(x, y, rotation = 3) + 현재 조각 종류(1) + 홀드 조각(1) + 배치 개수(2)
        bodySize = PossiblePlacements.HEADER_SIZE - 1

        if not self.EnsureBuffered(bodySize):
            return None

        buffer = self.recvBuffer
        base = self.recvOffset
        placementSize = PossiblePlacements.PLACEMENT_SIZE

        # 배치 개수 (리틀엔디안 2바이트, 본문 offset 7~8)
        placementCount = struct.unpack_from('<H', buffer, base + 7)[0]

        # 각 배치의 고정 메타데이터와 액션 시퀀스 길이를 더해 전체 메시지 길이를 먼저 구한다.
        offset = base + bodySize

        for _ in range(placementCount):
            if not self.EnsureBuffered(offset - base + placementSize):
                return None

            actionCount = struct.unpack_from('<H', buffer, offset + 9)[0]
            offset += placementSize + actionCount

            if not self.EnsureBuffered(offset - base):
                return None

        # 한 번만 파싱하고, Server.py가 재파싱하지 않도록 파싱된 객체를 반환한다.
        try:
            placements, end = PossiblePlacements.FromBody(buffer, base)
            self.recvOffset = end
            self.MaybeCompact()
            self.placementsByGameID[(self.sessionID, placements.gameID)] = placements

        except Exception as e:
            print(f"[WARN] Failed to parse placements: {e}")
            return None

        return placements

    # 클라이언트에게 문자열 전송 메소드
    def Send(self, message):
        if self.connectSocket is None:
            print("[WARN] 클라이언트가 연결되지 않았습니다. 메시지를 전송할 수 없습니다.")
            return

        # socket.send()는 일부만 전송할 수 있으므로 sendall()로 전체를 전송한다.
        if isinstance(message, str):
            self.connectSocket.sendall(message.encode())
        elif isinstance(message, bytes):
            self.connectSocket.sendall(message)
        elif isinstance(message, bytearray):
            self.connectSocket.sendall(bytes(message))
        else:
            self.connectSocket.sendall(str(message).encode())

    # 바이트 데이터를 클라이언트에 전송하는 메소드
    def SendBytes(self, data):
        if self.connectSocket is None:
            print("[WARN] 클라이언트가 연결되지 않았습니다. 데이터를 전송할 수 없습니다.")
            return

        if isinstance(data, (bytes, bytearray)):
            self.connectSocket.sendall(bytes(data))
        else:
            self.connectSocket.sendall(data)

    # 서버에서 선택한 경로 인덱스를 특정 게임에 응답
    def SelectPathIndex(self, index, gameID=None, sessionID=None, generation=None):
        def SendNoAction(message):
            # 선택할 후보가 없어도 클라이언트가 게임을 계속 진행할 수 있도록 NONE 액션을 보낸다.
            response = {
                "Type": "SelectPathIndex",
                "Status": "Response",
                "SessionID": str(sessionID) if sessionID is not None else str(self.sessionID),
                "GameID": str(gameID) if gameID is not None else "0",
                "Actions": ["NONE"],
                "Message": message,
            }
            if generation is not None:
                response["Generation"] = str(generation)

            self.Send(json.dumps(response, separators=(',', ':')))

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
            SendNoAction("NoPlacementsForGame")
            return

        # 후보가 없으면 클라이언트가 응답을 무한정 기다리지 않도록 NONE 액션을 보낸다.
        if not placements.placements:
            SendNoAction("EmptyPlacements")
            return

        # 인덱스가 범위를 벗어난 경우
        if idx < 0 or idx >= len(placements.placements):
            SendNoAction("IndexOutOfRange")
            return

        # 선택된 배치 가져오기
        selected = placements.placements[idx]
        actionNames = [action.name for action in selected.actions]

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
            "ActionCount": len(actionNames),
            "Actions": actionNames
        }
        if generation is not None:
            response["Generation"] = str(generation)

        self.Send(json.dumps(response, separators=(',', ':')))

    # 클라이언트 및 서버 소켓 종료 메소드
    def Close(self):
        # 클라이언트 연결 종료
        if self.connectSocket:
            self.connectSocket.close()

        # 서버 소켓 종료
        if self.server:
            self.server.close()
