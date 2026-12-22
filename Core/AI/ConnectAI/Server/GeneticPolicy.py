import json
import math
import os
import random

from GameState import GameState
from PossiblePlacements import PossiblePlacements, PIECE_CELLS

try:
    import numpy as np
except ImportError:  # NumPy가 없으면 단일 게놈 순수 Python 추론으로 폴백
    np = None

# (조각 종류, 회전) -> 조각이 차지하는 4칸 오프셋을 NumPy 인덱싱 테이블로 캐싱한다.
# 유효하지 않은 조합은 valid=False 로 표시해 느린 경로(보드 재구성)로 보낸다.
_PIECE_OFFSET_TABLE = None


def _get_piece_offset_table():
    global _PIECE_OFFSET_TABLE

    if _PIECE_OFFSET_TABLE is not None:
        return _PIECE_OFFSET_TABLE

    size = max(int(pieceType) for pieceType, _ in PIECE_CELLS) + 2
    syTable = np.full((size, 4, 4), -1, dtype=np.int64)
    sxTable = np.full((size, 4, 4), -1, dtype=np.int64)
    validTable = np.zeros((size, 4), dtype=bool)

    for (pieceType, rotation), cells in PIECE_CELLS.items():
        pieceIndex = int(pieceType)
        if len(cells) != 4:
            continue
        for k, (sy, sx) in enumerate(cells):
            syTable[pieceIndex, rotation, k] = sy
            sxTable[pieceIndex, rotation, k] = sx
        validTable[pieceIndex, rotation] = True

    _PIECE_OFFSET_TABLE = (syTable, sxTable, validTable)
    return _PIECE_OFFSET_TABLE


class GeneticPolicy:
    BOARD_CELLS = GameState.BOARD_HEIGHT * GameState.BOARD_WIDTH
    INPUTS = BOARD_CELLS + 5                                    # placed board + piece, x, y, rotation, hold
    HIDDEN = 6                                                  # 은닉층 뉴런 수
    POPULATION = 100                                            # population_size가 주어지지 않았을 때 사용하는 기본 게놈 수
    ELITE_COUNT = 5                                             # 다음 세대에 원본을 보존할 상위 게놈 수 (그룹 수)
    SMALL_MUTATION_RATE = 0.02                                  # 작은 변이의 유전자별 변이 확률
    SMALL_MUTATION_SIGMA = 0.04                                 # 작은 변이의 가우시안 표준편차
    LARGE_MUTATION_RATE = 0.08                                  # 큰 변이의 유전자별 변이 확률
    LARGE_MUTATION_SIGMA = 0.16                                 # 큰 변이의 가우시안 표준편차
    PLACEMENT_SCORE_BIAS = 2.0                                  # 배치 점수를 선택 logit에 반영하는 강도
    PLACEMENT_SCORE_SCALE = 200.0                               # 배치 점수 정규화 스케일 (tanh 입력)
    GENOME_LENGTH = HIDDEN * (INPUTS + 1) + HIDDEN + 1
    MODEL_PATH = os.path.join(os.path.dirname(__file__), "genetic_policy.json")

    def __init__(self, genome=None, model_path=None, initial_model_path=None):
        self.rng = random.Random()
        self.population = [list(genome) if genome is not None else self._random_genome()]
        self.model_path = model_path or self.MODEL_PATH
        self.initial_model_path = initial_model_path
        if genome is None:
            self._load()
        self._refresh_inference_weights()                   # 실시간 선택에서는 population[0]만 사용하므로 추론용 가중치를 한 번만 캐싱

    # 모델을 로드하고, 엘리트 게놈 목록과 세대 수를 반환
    @classmethod
    def LoadModel(cls, path=None):
        try:
            with open(path or cls.MODEL_PATH, "r", encoding="utf-8") as model:
                data = json.load(model)
                
            genomes = data.get("elites")
            
            if not genomes:
                legacyGenome = data.get("genome")
                genomes = [legacyGenome] if legacyGenome else []

            elites = [
                [float(value) for value in genome]
                for genome in genomes[:cls.ELITE_COUNT]
                if len(genome) == cls.GENOME_LENGTH
            ]
            
            return elites or None, int(data.get("generation", 0))
        
        except (OSError, ValueError, KeyError, TypeError):
            return None, 0

    # 모델을 저장 (실패하면 경고 메시지를 출력)
    @classmethod
    def SaveModel(cls, elites, generation, best_score, path=None):
        try:
            with open(path or cls.MODEL_PATH, "w", encoding="utf-8") as model:
                json.dump({
                    "genome": elites[0],
                    "elites": elites,
                    "generation": generation,
                    "bestScore": best_score,
                }, model)
                
        except OSError as error:
            print(f"[WARN] Could not save champion model: {error}")

    # 지정한 강도의 변이를 적용해 자손 게놈을 생성
    @classmethod
    def Mutate(cls, genome, rng, large=False):
        child = genome[:]
        rate = cls.LARGE_MUTATION_RATE if large else cls.SMALL_MUTATION_RATE
        sigma = cls.LARGE_MUTATION_SIGMA if large else cls.SMALL_MUTATION_SIGMA
        for index in range(len(child)):
            if rng.random() < rate:
                child[index] += rng.gauss(0.0, sigma)
        return child

    # 엘리트와 큰/작은 변이 자손으로 다음 세대의 인구를 생성
    # population_size가 주어지면 그 크기만큼 생성하고, 엘리트(그룹)별 크기를 최대 1개 차이로 균등하게 나눈다.
    @classmethod
    def CreatePopulation(cls, elites=None, generation=1, rng=None, population_size=None):
        rng = rng or random.Random()
        populationSize = cls.POPULATION if population_size is None else int(population_size)

        if populationSize <= 0:
            return []

        if not elites:
            return [cls._create_random_genome(rng) for _ in range(populationSize)]

        groupCount = max(1, min(cls.ELITE_COUNT, populationSize))
        baseGroupSize = populationSize // groupCount
        extraGroups = populationSize % groupCount              # 앞쪽 그룹부터 1개씩 더 배정한다.

        elites = [genome[:] for genome in elites[:cls.ELITE_COUNT]]
        if not elites:
            return [cls._create_random_genome(rng) for _ in range(populationSize)]

        # 엘리트 수가 그룹 수보다 적으면(예: 이전 버전 저장 파일) 챔피언 변이로 부족한 부모를 채운다.
        while len(elites) < groupCount:
            elites.append(cls.Mutate(elites[0], rng, large=False))

        population = []
        for eliteIndex in range(groupCount):
            elite = elites[eliteIndex]
            groupSize = baseGroupSize + (1 if eliteIndex < extraGroups else 0)
            offspringCount = groupSize - 1

            population.append(elite[:])

            if offspringCount <= 0:
                continue

            # 자손을 큰/작은 변이로 최대한 절반씩 나누고, 그룹/세대에 따라 순서를 번갈아 배치한다.
            largeCount = (offspringCount + 1) // 2
            if (eliteIndex + generation) % 2:
                largeCount = offspringCount - largeCount

            smallCount = offspringCount - largeCount
            if largeCount <= smallCount:
                population.extend(cls.Mutate(elite, rng, large=True) for _ in range(largeCount))
                population.extend(cls.Mutate(elite, rng, large=False) for _ in range(smallCount))
            else:
                population.extend(cls.Mutate(elite, rng, large=False) for _ in range(smallCount))
                population.extend(cls.Mutate(elite, rng, large=True) for _ in range(largeCount))

        if len(population) != populationSize:
            raise RuntimeError(f"Invalid next generation size: {len(population)} (expected {populationSize})")
        return population

    @classmethod
    def _create_random_genome(cls, rng):
        return [rng.uniform(-0.1, 0.1) for _ in range(cls.GENOME_LENGTH)]

    def _random_genome(self):
        return [self.rng.uniform(-0.1, 0.1) for _ in range(self.GENOME_LENGTH)]

    def _load(self):
        paths = [self.model_path]
        if self.initial_model_path and self.initial_model_path not in paths:
            paths.append(self.initial_model_path)

        for path in paths:
            try:
                with open(path, "r", encoding="utf-8") as model:
                    genome = json.load(model)["genome"]
                if len(genome) == self.GENOME_LENGTH:
                    self.population[0] = [float(value) for value in genome]
                    return
            except (OSError, ValueError, KeyError, TypeError):
                continue

    def _logit(self, genome, features):
        offset = 0
        hidden = []
        for _ in range(self.HIDDEN):
            total = genome[offset + self.INPUTS]
            total += sum(genome[offset + i] * features[i] for i in range(self.INPUTS))
            hidden.append(math.tanh(total))
            offset += self.INPUTS + 1
        outputWeights = genome[offset:offset + self.HIDDEN]
        bias = genome[offset + self.HIDDEN]
        return sum(weight * value for weight, value in zip(outputWeights, hidden)) + bias

    @staticmethod
    def _features(placement):
        board = [value for row in placement.boardAfter for value in row]
        expected = GeneticPolicy.BOARD_CELLS
        if len(board) != expected:
            raise ValueError(f"후보 보드 크기 오류: {len(board)} (expected {expected})")
        # BoardState is sent in its native row order with its piece-type values.
        boardFeatures = [float(value) / 7.0 for value in board]
        boardFeatures.extend([
            int(placement.pieceType) / 7.0,
            placement.x / max(1, GameState.BOARD_WIDTH - 1),
            placement.y / max(1, GameState.BOARD_HEIGHT - 1),
            placement.rotation / 3.0,
            float(placement.usedHold),
        ])
        return boardFeatures

    @staticmethod
    def _softmax(values):
        peak = max(values)
        exponents = [math.exp(max(-60.0, value - peak)) for value in values]
        total = sum(exponents)
        return [value / total for value in exponents]

    def _probabilities(self, genome, samples):
        return self._softmax([self._logit(genome, features) for features, _ in samples])

    # 저장된 최선 게놈(population[0])을 NumPy 행렬로 캐싱한다.
    def _refresh_inference_weights(self):
        self._weights = None
        self._outputWeights = None
        self._outputBias = 0.0

        if np is None:
            return

        genome = self.population[0]
        offset = self.HIDDEN * (self.INPUTS + 1)
        self._weights = np.asarray(genome[:offset], dtype=np.float64).reshape(self.HIDDEN, self.INPUTS + 1)
        self._outputWeights = np.asarray(genome[offset:offset + self.HIDDEN], dtype=np.float64)
        self._outputBias = float(genome[offset + self.HIDDEN])

    # 후보 배치들의 특징 행렬을 한 번에 순전파하여 로짓을 반환한다.
    def _forward_logits(self, featureRows):
        if self._weights is None:
            genome = self.population[0]
            return [self._logit(genome, features) for features in featureRows]

        features = np.asarray(featureRows, dtype=np.float64)
        biased = np.concatenate([features, np.ones((features.shape[0], 1), dtype=np.float64)], axis=1)
        hidden = np.tanh(biased @ self._weights.T)
        return hidden @ self._outputWeights + self._outputBias

    @staticmethod
    def _softmax_flat(values):
        if np is not None and isinstance(values, np.ndarray):
            shifted = np.maximum(values - np.max(values), -60.0)
            exponents = np.exp(shifted)
            return exponents / exponents.sum()

        peak = max(values)
        exponents = [math.exp(max(-60.0, value - peak)) for value in values]
        total = sum(exponents)
        return [value / total for value in exponents]

    # 후보 배치 전체의 특징 행렬을 NumPy로 한 번에 구성한다.
    # 후보 보드는 (배치 전 보드 + 조각 스탬프 + 필요 시 줄 제거)로 만들어지므로,
    # 줄이 지워지지 않는 대부분의 후보는 배치 전 보드를 복사한 뒤 조각이 차지하는 칸만 덮어쓰면 된다.
    def _build_feature_matrix(self, placements, boardBefore):
        height = GameState.BOARD_HEIGHT
        width = GameState.BOARD_WIDTH
        cells = height * width
        count = len(placements)

        base = np.asarray(boardBefore, dtype=np.int64)
        baseNonZeroPerRow = np.count_nonzero(base, axis=1)
        baseFlat = base.reshape(-1).astype(np.float64) / 7.0

        # 배치 전 보드에 이미 가득 찬 줄이 있으면(정상 게임에서는 발생하지 않음)
        # 모든 후보를 느린 경로로 보내 줄 제거 결과를 정확히 재현한다.
        baseHasFullRow = bool(np.any(baseNonZeroPerRow >= width))

        # 후보 메타데이터를 NumPy 배열로 모아 조각 스탬프를 한 번에 계산한다.
        pieceTypes = np.fromiter((int(p.pieceType) for p in placements), dtype=np.int64, count=count)
        xs = np.fromiter((p.x for p in placements), dtype=np.int64, count=count)
        ys = np.fromiter((p.y for p in placements), dtype=np.int64, count=count)
        rotationsRaw = np.fromiter((p.rotation for p in placements), dtype=np.int64, count=count)
        rotations = rotationsRaw % 4

        syTable, sxTable, validTable = _get_piece_offset_table()
        valid = validTable[pieceTypes, rotations]          # (N,)
        sy = syTable[pieceTypes, rotations]                # (N, 4): 조각 4칸의 행 오프셋
        sx = sxTable[pieceTypes, rotations]                # (N, 4): 조각 4칸의 열 오프셋

        boardY = height - (ys[:, None] + sy + 1)           # (N, 4): 보드 행 좌표
        boardX = xs[:, None] + sx                          # (N, 4): 보드 열 좌표

        inBounds = (
            valid[:, None]
            & (boardY >= 0) & (boardY < height)
            & (boardX >= 0) & (boardX < width)
        )

        # 조각이 닿는 줄마다 칸 수를 세어 줄이 가득 차는 후보를 판별한다.
        rowCounts = (
            (boardY[:, :, None] == np.arange(height)[None, None, :]) & inBounds[:, :, None]
        ).sum(axis=1)                                      # (N, height)

        clearsLine = (
            ((baseNonZeroPerRow[None, :] + rowCounts) >= width) & (rowCounts > 0)
        ).any(axis=1)

        if baseHasFullRow:
            clearsLine[:] = True

        boards = np.tile(baseFlat, (count, 1))

        # 줄이 지워지지 않는 후보는 조각이 차지하는 칸만 덮어쓴다.
        stampMask = inBounds & ~clearsLine[:, None]
        flatIndex = boardY * width + boardX
        candidateIndex = np.nonzero(stampMask)[0]
        cellIndex = flatIndex[stampMask]
        boards[candidateIndex, cellIndex] = pieceTypes[candidateIndex] / 7.0

        slowIndices = np.nonzero(clearsLine)[0]

        # 줄이 지워지는 소수 후보만 보드를 직접 재구성해 특징을 채운다.
        for index in slowIndices:
            board = [row[:] for row in boardBefore]
            value = int(pieceTypes[index])

            for k in range(4):
                if not inBounds[index, k]:
                    continue
                board[boardY[index, k]][boardX[index, k]] = value

            PossiblePlacements.ClearFullLines(board)
            boards[index, :cells] = np.asarray(
                [cell for row in board for cell in row], dtype=np.float64
            ) / 7.0

        features = np.empty((count, cells + 5), dtype=np.float64)
        features[:, :cells] = boards
        features[:, cells] = pieceTypes / 7.0
        features[:, cells + 1] = xs / max(1, width - 1)
        features[:, cells + 2] = ys / max(1, height - 1)
        features[:, cells + 3] = rotationsRaw / 3.0
        features[:, cells + 4] = np.fromiter(
            (float(p.usedHold) for p in placements), dtype=np.float64, count=count
        )
        return features

    def Select(self, placements, boardBefore=None):
        if not placements:
            return 0, []

        # Neural action is discrete: (piece type, x, y, rotation, hold) -> wire index.
        indexByAction = {}
        for index, placement in enumerate(placements):
            indexByAction.setdefault(self._action_key(placement), index)

        # 실시간 선택 경로: 저장된 최선 게놈으로 한 번만 추론한다.
        if np is not None and boardBefore is not None:
            featureMatrix = self._build_feature_matrix(placements, boardBefore)
            logits = self._forward_logits(featureMatrix)
        else:
            # NumPy가 없거나 보드가 주어지지 않은 경우의 폴백: 후보 보드를 직접 재구성한다.
            if boardBefore is not None:
                for placement in placements:
                    board = [row[:] for row in boardBefore]
                    PossiblePlacements.ApplyPiece(
                        board, placement.pieceType, placement.x, placement.y, placement.rotation
                    )
                    PossiblePlacements.ClearFullLines(board)
                    placement.boardAfter = board

            featureRows = [self._features(placement) for placement in placements]
            logits = self._forward_logits(featureRows)

        # ScoreManager가 계산한 배치 점수(높이/구멍/울퉁불퉁함/홀드 페널티 포함)를 logit 바이어스로 반영한다.
        # 신경망은 보드 셀만 보고 높이를 직접 알기 어려우므로, 이미 계산된 페널티를 선택에 직접 되먹여
        # 높게 쌓는 배치가 뽑히는 것을 억제한다. tanh로 정규화해 점수가 극단적으로 커도 한쪽으로 쏠리지 않게 한다.
        scoreBiases = [
            self.PLACEMENT_SCORE_BIAS * math.tanh(placement.score / self.PLACEMENT_SCORE_SCALE)
            for placement in placements
        ]

        if np is not None:
            logits = np.asarray(logits, dtype=np.float64) + np.asarray(scoreBiases, dtype=np.float64)
        else:
            logits = [logit + bias for logit, bias in zip(logits, scoreBiases)]

        probabilities = self._softmax_flat(logits)

        if np is not None:
            chosen = int(np.argmax(probabilities))
            probabilities = probabilities.tolist()
        else:
            chosen = max(range(len(probabilities)), key=probabilities.__getitem__)

        return indexByAction[self._action_key(placements[chosen])], probabilities

    def GetGenome(self):
        return self.population[0]

    @staticmethod
    def _action_key(placement):
        return (int(placement.pieceType), placement.x, placement.y,
                placement.rotation, bool(placement.usedHold))

