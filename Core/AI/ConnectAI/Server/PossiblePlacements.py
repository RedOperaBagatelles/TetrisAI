from dataclasses import dataclass
from enum import IntEnum
import struct
from typing import List, Optional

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


# 각 조각의 [회전][행][열] 형태 데이터 (Core/Pieces/*Piece.h 의 rotateShape 와 값이 반드시 일치해야 함)
SHAPE_TABLES = {
    PieceType.I: (
        ((0, 0, 0, 0), (1, 1, 1, 1), (0, 0, 0, 0), (0, 0, 0, 0)),
        ((0, 0, 1, 0), (0, 0, 1, 0), (0, 0, 1, 0), (0, 0, 1, 0)),
        ((0, 0, 0, 0), (0, 0, 0, 0), (1, 1, 1, 1), (0, 0, 0, 0)),
        ((0, 1, 0, 0), (0, 1, 0, 0), (0, 1, 0, 0), (0, 1, 0, 0)),
    ),
    PieceType.J: (
        ((0, 0, 0, 0), (1, 0, 0, 0), (1, 1, 1, 0), (0, 0, 0, 0)),
        ((0, 1, 1, 0), (0, 1, 0, 0), (0, 1, 0, 0), (0, 0, 0, 0)),
        ((0, 0, 0, 0), (1, 1, 1, 0), (0, 0, 1, 0), (0, 0, 0, 0)),
        ((0, 1, 0, 0), (0, 1, 0, 0), (1, 1, 0, 0), (0, 0, 0, 0)),
    ),
    PieceType.L: (
        ((0, 0, 0, 0), (0, 0, 1, 0), (1, 1, 1, 0), (0, 0, 0, 0)),
        ((0, 1, 0, 0), (0, 1, 0, 0), (0, 1, 1, 0), (0, 0, 0, 0)),
        ((0, 0, 0, 0), (1, 1, 1, 0), (1, 0, 0, 0), (0, 0, 0, 0)),
        ((1, 1, 0, 0), (0, 1, 0, 0), (0, 1, 0, 0), (0, 0, 0, 0)),
    ),
    PieceType.O: (
        ((0, 1, 1, 0), (0, 1, 1, 0), (0, 0, 0, 0), (0, 0, 0, 0)),
        ((0, 1, 1, 0), (0, 1, 1, 0), (0, 0, 0, 0), (0, 0, 0, 0)),
        ((0, 1, 1, 0), (0, 1, 1, 0), (0, 0, 0, 0), (0, 0, 0, 0)),
        ((0, 1, 1, 0), (0, 1, 1, 0), (0, 0, 0, 0), (0, 0, 0, 0)),
    ),
    PieceType.S: (
        ((0, 0, 0, 0), (0, 1, 1, 0), (1, 1, 0, 0), (0, 0, 0, 0)),
        ((0, 1, 0, 0), (0, 1, 1, 0), (0, 0, 1, 0), (0, 0, 0, 0)),
        ((0, 0, 0, 0), (0, 1, 1, 0), (1, 1, 0, 0), (0, 0, 0, 0)),
        ((0, 1, 0, 0), (0, 1, 1, 0), (0, 0, 1, 0), (0, 0, 0, 0)),
    ),
    PieceType.T: (
        ((0, 0, 0, 0), (0, 1, 0, 0), (1, 1, 1, 0), (0, 0, 0, 0)),
        ((0, 1, 0, 0), (0, 1, 1, 0), (0, 1, 0, 0), (0, 0, 0, 0)),
        ((0, 0, 0, 0), (1, 1, 1, 0), (0, 1, 0, 0), (0, 0, 0, 0)),
        ((0, 1, 0, 0), (1, 1, 0, 0), (0, 1, 0, 0), (0, 0, 0, 0)),
    ),
    PieceType.Z: (
        ((0, 0, 0, 0), (1, 1, 0, 0), (0, 1, 1, 0), (0, 0, 0, 0)),
        ((0, 0, 1, 0), (0, 1, 1, 0), (0, 1, 0, 0), (0, 0, 0, 0)),
        ((0, 0, 0, 0), (1, 1, 0, 0), (0, 1, 1, 0), (0, 0, 0, 0)),
        ((0, 0, 1, 0), (0, 1, 1, 0), (0, 1, 0, 0), (0, 0, 0, 0)),
    ),
}


# (조각 종류, 회전) -> 조각이 실제로 차지하는 (행, 열) 오프셋 목록
# 후보 보드의 조각 스탬프를 NumPy로 벡터화할 때 사용한다.
PIECE_CELLS = {
    (pieceType, rotation): tuple(
        (sy, sx)
        for sy in range(4)
        for sx in range(4)
        if SHAPE_TABLES[pieceType][rotation][sy][sx]
    )
    for pieceType in SHAPE_TABLES
    for rotation in range(4)
}


# 하나의 배치(조각을 놓을 위치와 회전 상태, 도달하기 위한 행동 시퀀스)를 나타내는 클래스
@dataclass(slots=True)
class Placement:
    x        : int            # 조각을 놓을 X 위치
    y        : int            # 조각을 놓을 Y 위치
    rotation : int            # 조각을 놓을 회전 상태
    pieceType: PieceType      # 최종적으로 놓이는 조각 종류
    usedHold : bool           # 해당 배치에서 홀드를 사용했는지 여부
    score    : int            # ScoreManager가 계산한 평가 점수
    actionBytes: bytes = b""  # 행동 시퀀스의 원시 바이트 (선택된 후보만 지연 디코딩)
    boardAfter: Optional[List[List[int]]] = None # 조각 배치 및 줄 제거 후 보드 (필요 시 재구성)

    @property
    def actions(self) -> List[AIAction]:
        # 시각화 등에서만 사용되므로 실제로 접근할 때만 열거형으로 변환한다.
        return [AIAction(value) for value in self.actionBytes]


# 클라이언트로부터 수신한 가능한 배치 목록을 나타내는 클래스 (Core/AI/ConnectAI/PiecePlacementSender 대응)
@dataclass(slots=True)
class PossiblePlacements:
    MESSAGE_TYPE = 0x02  # PiecePlacementSender::messageType (possible_placements 메시지 식별 바이트)

    # 헤더(1) + gameID(GameState.GAME_ID_SIZE) + 현재 조각(x, y, rotation = 3, type = 1) + 홀드 조각(1) + 배치 개수(2)
    HEADER_SIZE = 1 + GameState.GAME_ID_SIZE + 3 + 1 + 1 + 2

    # 위치(x, y, rotation = 3) + 조각 종류(1) + 홀드 사용 여부(1) + 점수(4) + 액션 개수(2)
    # 배치 후 보드는 더 이상 전송되지 않으며 서버가 재구성한다.
    PLACEMENT_SIZE = 3 + 1 + 1 + 4 + 2

    gameID       : int                 # 대상 게임 ID (세션 내에서 1부터 시작)
    x            : int                 # 현재 조각의 X 위치
    y            : int                 # 현재 조각의 Y 위치
    rotation     : int                 # 현재 조각의 회전 상태
    currentPiece : PieceType           # 현재 조각의 종류
    holdPiece    : PieceType           # 홀드 조각의 종류 (HOLDING 액션으로 꺼내게 될 조각)
    placements   : List[Placement]     # 조각을 놓을 수 있는 모든 경우의 수

    @classmethod
    def Configure(cls):
        cls.PLACEMENT_SIZE = 3 + 1 + 1 + 4 + 2

    # PiecePlacementSender::Send() 와 동일한 순서로 바이트를 파싱해 PossiblePlacements 객체로 변환
    @classmethod
    def FromBytes(thisClass, data: bytes) -> "PossiblePlacements":
        if len(data) < thisClass.HEADER_SIZE:
            raise ValueError(f"잘못된 배치 메시지 크기 : {len(data)} (expected >= {thisClass.HEADER_SIZE})")

        if data[0] != thisClass.MESSAGE_TYPE:
            raise ValueError(f"잘못된 메시지 유형 : {data[0]:#x} (expected {thisClass.MESSAGE_TYPE:#x})")

        placements, offset = thisClass.FromBody(data, 1)

        # 남은 바이트가 있으면 잘못된 메시지
        if offset != len(data):
            raise ValueError(f"잘못된 배치 메시지 크기 : {len(data)} (expected {offset})")

        return placements

    # 메시지 유형 바이트 다음(게임 ID부터)부터 파싱한다.
    # data 로 bytes/bytearray/memoryview 를 모두 받을 수 있어, 수신 버퍼에서 복사 없이 바로 파싱할 수 있다.
    @classmethod
    def FromBody(thisClass, data, start: int):
        offset = start

        # 대상 게임 ID (리틀엔디안 u16)
        gameID = struct.unpack_from('<H', data, offset)[0]
        offset += GameState.GAME_ID_SIZE

        # 현재 조각의 위치/회전 상태, 현재 조각과 홀드 조각의 종류 (x, y는 부호 있는 8비트 정수)
        x, y, rotation, currentPiece, holdPiece = struct.unpack_from('<bbBBB', data, offset)
        offset += 5

        # 배치 개수 (리틀엔디안 u16)
        placementCount = struct.unpack_from('<H', data, offset)[0]
        offset += 2

        placements = []
        append = placements.append
        placementSize = thisClass.PLACEMENT_SIZE

        for _ in range(placementCount):
            # 배치의 위치/회전/최종 조각/홀드 여부/점수/액션 개수 (x, y는 부호 있는 8비트 정수)
            placementX, placementY, placementRotation, pieceType, usedHold, score, actionCount = \
                struct.unpack_from('<bbBBBiH', data, offset)
            offset += placementSize

            # 액션 시퀀스는 원시 바이트로만 보관하고, 선택된 후보에 대해서만 지연 디코딩한다.
            actionBytes = bytes(data[offset:offset + actionCount])
            offset += actionCount

            append(Placement(
                x=placementX,
                y=placementY,
                rotation=placementRotation,
                pieceType=PieceType(pieceType),
                usedHold=bool(usedHold),
                score=score,
                actionBytes=actionBytes,
            ))

        return thisClass(
            gameID=gameID,
            x=x,
            y=y,
            rotation=rotation,
            currentPiece=PieceType(currentPiece),
            holdPiece=PieceType(holdPiece),
            placements=placements,
        ), offset

    # 배치 전 보드에 각 배치를 적용해 배치 후 보드를 재구성한다.
    # Core/AI/Control/PiecePlacementExplorer.cpp 의 ApplyPiece + BoardState::ClearFullLines 와 동일한 규칙을 따른다.
    def AttachBoardAfter(self, boardBefore: List[List[int]]) -> None:
        if boardBefore is None:
            raise ValueError(f"gameID={self.gameID} 의 배치 전 보드가 없어 배치 후 보드를 재구성할 수 없습니다.")

        for placement in self.placements:
            board = [row[:] for row in boardBefore]
            PossiblePlacements.ApplyPiece(board, placement.pieceType, placement.x, placement.y, placement.rotation)
            PossiblePlacements.ClearFullLines(board)
            placement.boardAfter = board

    @staticmethod
    def ApplyPiece(board: List[List[int]], pieceType: PieceType, x: int, y: int, rotation: int) -> None:
        shapes = SHAPE_TABLES.get(pieceType)
        if shapes is None:
            return

        shape = shapes[rotation % 4]
        pieceValue = int(pieceType)

        for sy in range(4):
            row = shape[sy]
            boardY = GameState.BOARD_HEIGHT - (y + sy + 1)
            if boardY < 0 or boardY >= GameState.BOARD_HEIGHT:
                continue

            targetRow = board[boardY]
            for sx in range(4):
                if row[sx] == 0:
                    continue

                boardX = x + sx
                if boardX < 0 or boardX >= GameState.BOARD_WIDTH:
                    continue

                targetRow[boardX] = pieceValue

    @staticmethod
    def ClearFullLines(board: List[List[int]]) -> int:
        height = GameState.PLAYFIELD_HEIGHT
        width = GameState.BOARD_WIDTH
        linesRemoved = 0

        for i in range(height):
            row = board[i]
            isFull = all(row[j] != 0 for j in range(width))

            if isFull:
                linesRemoved += 1
                continue

            if linesRemoved > 0:
                board[i - linesRemoved] = row[:]

        if linesRemoved > 0:
            for i in range(height - linesRemoved, height):
                board[i] = [0] * width

        return linesRemoved
