import json
import math
import os
import random

from GameState import GameState

class GeneticPolicy:
    BOARD_CELLS = GameState.BOARD_HEIGHT * GameState.BOARD_WIDTH
    INPUTS = BOARD_CELLS + 5  # placed board + piece, x, y, rotation, hold
    HIDDEN = 6
    POPULATION = 12
    GENERATIONS = 4
    MODEL_PATH = os.path.join(os.path.dirname(__file__), "genetic_policy.json")

    def __init__(self):
        self.rng = random.Random()
        self.population = [self._random_genome() for _ in range(self.POPULATION)]
        self._load()

    def _random_genome(self):
        count = self.HIDDEN * (self.INPUTS + 1) + self.HIDDEN + 1
        return [self.rng.uniform(-0.1, 0.1) for _ in range(count)]

    def _load(self):
        try:
            with open(self.MODEL_PATH, "r", encoding="utf-8") as model:
                genome = json.load(model)["genome"]
            if len(genome) == len(self._random_genome()):
                self.population[0] = [float(value) for value in genome]
        except (OSError, ValueError, KeyError, TypeError):
            pass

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

    def Select(self, placements):
        if not placements:
            return 0, []

        # Neural action is discrete: (piece type, x, y, rotation, hold) -> wire index.
        indexByAction = {}
        for index, placement in enumerate(placements):
            indexByAction.setdefault(self._action_key(placement), index)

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
        probabilities = self._probabilities(best, samples)
        try:
            with open(self.MODEL_PATH, "w", encoding="utf-8") as model:
                json.dump({"genome": best}, model)
        except OSError as error:
            print(f"[WARN] Could not save genetic policy: {error}")

        chosen = max(range(len(probabilities)), key=probabilities.__getitem__)
        return indexByAction[self._action_key(placements[chosen])], probabilities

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
