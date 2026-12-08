import json
import math
import os
import random

from GameState import GameState

try:
    import numpy as np
except ImportError:  # NumPy가 없으면 단일 게놈 순수 Python 추론으로 폴백
    np = None

class GeneticPolicy:
    BOARD_CELLS = GameState.BOARD_HEIGHT * GameState.BOARD_WIDTH
    INPUTS = BOARD_CELLS + 5  # placed board + piece, x, y, rotation, hold
    HIDDEN = 6
    POPULATION = 12
    GENERATIONS = 4
    SAVE_INTERVAL = 100
    GENOME_LENGTH = HIDDEN * (INPUTS + 1) + HIDDEN + 1
    MODEL_PATH = os.path.join(os.path.dirname(__file__), "genetic_policy.json")

    def __init__(self, model_path=None, initial_model_path=None):
        self.rng = random.Random()
        self.population = [self._random_genome()]           # 실시간 선택에는 population[0]만 필요하므로 나머지 개체는 Evolve() 시점에 생성한다.
        self.model_path = model_path or self.MODEL_PATH
        self.initial_model_path = initial_model_path
        self.selections_since_save = 0
        self._load()
        self._refresh_inference_weights()                   # 실시간 선택에서는 population[0]만 사용하므로 추론용 가중치를 한 번만 캐싱한다.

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

    def Select(self, placements):
        if not placements:
            return 0, []

        # Neural action is discrete: (piece type, x, y, rotation, hold) -> wire index.
        indexByAction = {}
        for index, placement in enumerate(placements):
            indexByAction.setdefault(self._action_key(placement), index)

        # 실시간 선택 경로: 진화 연산 없이 저장된 최선 게놈으로 한 번만 추론한다.
        featureRows = [self._features(placement) for placement in placements]
        logits = self._forward_logits(featureRows)
        probabilities = self._softmax_flat(logits)

        if np is not None:
            chosen = int(np.argmax(probabilities))
            probabilities = probabilities.tolist()
        else:
            chosen = max(range(len(probabilities)), key=probabilities.__getitem__)

        return indexByAction[self._action_key(placements[chosen])], probabilities

    # 필요할 때만 호출하는 오프라인 진화 학습 (실시간 Select 경로에서는 호출하지 않음)
    def Evolve(self, placements):
        if not placements:
            return

        # 오프라인 학습 시점에만 나머지 개체를 채운다.
        while len(self.population) < self.POPULATION:
            self.population.append(self._random_genome())

        samples = [
            (self._features(placement), placement.score / 300.0)
            for placement in placements
        ]
        targetProbabilities = self._softmax([target for _, target in samples])
        samples = [(features, target) for (features, _), target in zip(samples, targetProbabilities)]

        population = self.population
        for _ in range(self.GENERATIONS):
            ranked = sorted(((self._loss(genome, samples), genome) for genome in population), key=lambda item: item[0])
            parents = [genome for _, genome in ranked[:3]]
            population = [genome[:] for genome in parents]
            while len(population) < self.POPULATION:
                child = self.rng.choice(parents)[:]
                for i in range(len(child)):
                    if self.rng.random() < 0.04:
                        child[i] += self.rng.gauss(0.0, 0.08)
                population.append(child)

        self.population = population
        best = min(population, key=lambda genome: self._loss(genome, samples))
        self.population[0] = best[:]
        self._refresh_inference_weights()
        self.selections_since_save += 1
        if self.selections_since_save >= self.SAVE_INTERVAL:
            self.Save()

    def Save(self):
        if self.selections_since_save == 0:
            return

        try:
            with open(self.model_path, "w", encoding="utf-8") as model:
                json.dump({"genome": self.population[0]}, model)
            self.selections_since_save = 0
        except OSError as error:
            print(f"[WARN] Could not save genetic policy: {error}")

    @staticmethod
    def _action_key(placement):
        return (int(placement.pieceType), placement.x, placement.y,
                placement.rotation, bool(placement.usedHold))

    def _loss(self, genome, samples):
        if not samples:
            return float("inf")
        probabilities = self._probabilities(genome, samples)
        return -sum(target * math.log(max(1e-12, probability))
                    for probability, (_, target) in zip(probabilities, samples))
