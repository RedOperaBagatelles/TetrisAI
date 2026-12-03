from dataclasses import dataclass
from enum import IntEnum
from typing import List

from GameState import GameState, PieceType


# AI가 수행할 수 있는 행동을 나타내는 열거형 (Core/AI/AIInput.h 의 enum class AIAction 과 값이 반드시 일치해야 함)
class AIAction(IntEnum):
    NONE                    = 0
    MOVE_LEFT               = 1
    MOVE_RIGHT              = 2
    MOVE_DOWN               = 3
    ROTATE_CLOCKWISE        = 4
    ROTATE_COUNTERCLOCKWISE = 5
    HARD_DROP               = 6
    HOLDING                 = 7


# 하나의 배치(조각을 놓을 위치와 회전 상태, 도달하기 위한 행동 시퀀스)를 나타내는 클래스
@dataclass
class Placement:
    x        : int            # 조각을 놓을 X 위치
    y        : int            # 조각을 놓을 Y 위치
    rotation : int            # 조각을 놓을 회전 상태
    pieceType: PieceType      # 최종적으로 놓이는 조각 종류
    usedHold : bool           # 해당 배치에서 홀드를 사용했는지 여부
    score    : int            # ScoreManager가 계산한 평가 점수
    boardAfter: List[List[int]] # 조각 배치 및 줄 제거 후 보드
    actions  : List[AIAction] # 해당 위치까지 도달하기 위한 행동들의 시퀀스


# 클라이언트로부터 수신한 가능한 배치 목록을 나타내는 클래스 (Core/AI/ConnectAI/PiecePlacementSender 대응)
@dataclass
class PossiblePlacements:
    MESSAGE_TYPE = 0x02  # PiecePlacementSender::messageType (possible_placements 메시지 식별 바이트)

    # 헤더(1) + gameID(GameState.GAME_ID_SIZE) + 현재 조각(x, y, rotation = 3, type = 1) + 홀드 조각(1) + 배치 개수(2)
    HEADER_SIZE = 1 + GameState.GAME_ID_SIZE + 3 + 1 + 1 + 2

    # 위치(x, y, rotation = 3) + 조각 종류(1) + 홀드 사용 여부(1) + 점수(4) + 액션 개수(2) + 배치 후 보드 + 액션 시퀀스
    BOARD_CELL_COUNT = GameState.BOARD_HEIGHT * GameState.BOARD_WIDTH
    PLACEMENT_SIZE = 3 + 1 + 1 + 4 + 2 + BOARD_CELL_COUNT

    gameID       : int                 # 대상 게임 ID (세션 내에서 1부터 시작)
    x            : int                 # 현재 조각의 X 위치
    y            : int                 # 현재 조각의 Y 위치
    rotation     : int                 # 현재 조각의 회전 상태
    currentPiece : PieceType           # 현재 조각의 종류
    holdPiece    : PieceType           # 홀드 조각의 종류 (HOLDING 액션으로 꺼내게 될 조각)
    placements   : List[Placement]     # 조각을 놓을 수 있는 모든 경우의 수

    @classmethod
    def Configure(cls):
        cls.BOARD_CELL_COUNT = GameState.BOARD_HEIGHT * GameState.BOARD_WIDTH
        cls.PLACEMENT_SIZE = 3 + 1 + 1 + 4 + 2 + cls.BOARD_CELL_COUNT

    # PiecePlacementSender::Send() 와 동일한 순서로 바이트를 파싱해 PossiblePlacements 객체로 변환
    @classmethod
    def FromBytes(thisClass, data: bytes) -> "PossiblePlacements":
        if len(data) < thisClass.HEADER_SIZE:
            raise ValueError(f"잘못된 배치 메시지 크기 : {len(data)} (expected >= {thisClass.HEADER_SIZE})")

        if data[0] != thisClass.MESSAGE_TYPE:
            raise ValueError(f"잘못된 메시지 유형 : {data[0]:#x} (expected {thisClass.MESSAGE_TYPE:#x})")

        offset = 1

        # 대상 게임 ID 파싱 (리틀엔디안 u16, 1~65535)
        gameID = int.from_bytes(data[offset:offset + GameState.GAME_ID_SIZE], 'little')
        offset += GameState.GAME_ID_SIZE

        # 현재 조각의 위치와 회전 상태, 현재 조각과 홀드 조각의 종류 파싱 (x, y는 부호 있는 8비트 정수)
        x = int.from_bytes(data[offset:offset + 1], 'little', signed=True)
        y = int.from_bytes(data[offset + 1:offset + 2], 'little', signed=True)
        rotation = data[offset + 2]
        currentPiece = PieceType(data[offset + 3])
        holdPiece = PieceType(data[offset + 4])
        offset += 5

        # 배치 개수 파싱 (리틀엔디안 2바이트)
        placementCount = int.from_bytes(data[offset:offset + 2], 'little')
        offset += 2

        placements = []

        for _ in range(placementCount):
            if offset + thisClass.PLACEMENT_SIZE > len(data):
                raise ValueError(f"배치 데이터가 끊겼습니다 : {len(data)}바이트, offset={offset}")

            # 배치의 위치/회전/최종 조각/홀드 여부/점수/액션 개수 파싱 (x, y는 부호 있는 8비트 정수)
            placementX = int.from_bytes(data[offset:offset + 1], 'little', signed=True)
            placementY = int.from_bytes(data[offset + 1:offset + 2], 'little', signed=True)
            placementRotation = data[offset + 2]
            pieceType = PieceType(data[offset + 3])
            usedHold = bool(data[offset + 4])
            score = int.from_bytes(data[offset + 5:offset + 9], 'little', signed=True)
            actionCount = int.from_bytes(data[offset + 9:offset + 11], 'little')
            offset += 11

            boardEnd = offset + thisClass.BOARD_CELL_COUNT
            if boardEnd > len(data):
                raise ValueError(f"배치 후 보드 데이터가 끊겼습니다 : {len(data)}바이트, offset={offset}")
            flatBoard = data[offset:boardEnd]
            boardAfter = [
                list(flatBoard[y * GameState.BOARD_WIDTH:(y + 1) * GameState.BOARD_WIDTH])
                for y in range(GameState.BOARD_HEIGHT)
            ]
            offset = boardEnd

            if offset + actionCount > len(data):
                raise ValueError(f"액션 데이터가 끊겼습니다 : {len(data)}바이트, offset={offset}")

            # 액션 시퀀스 파싱
            actions = [AIAction(value) for value in data[offset:offset + actionCount]]
            offset += actionCount

            placements.append(Placement(
                x=placementX,
                y=placementY,
                rotation=placementRotation,
                pieceType=pieceType,
                usedHold=usedHold,
                score=score,
                boardAfter=boardAfter,
                actions=actions,
            ))

        # 남은 바이트가 있으면 잘못된 메시지
        if offset != len(data):
            raise ValueError(f"잘못된 배치 메시지 크기 : {len(data)} (expected {offset})")

        return thisClass(gameID=gameID, x=x, y=y, rotation=rotation, currentPiece=currentPiece, holdPiece=holdPiece, placements=placements)
