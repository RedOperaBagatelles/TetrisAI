#pragma once

#include "Core/BoardState.h"
#include "Utility/Type.h"

#include <atomic>

// 게임 점수와 AI 배치 평가 점수를 함께 관리하는 클래스
class ScoreManager
{
public:
	struct Metrics
	{
		int aggregateHeight = 0;	// 열 높이의 합
		int holes = 0;				// 블록 위에 생긴 빈 칸 수
		int bumpiness = 0;			// 인접한 열 높이 차이의 합
	};

	static constexpr int LineScore(int lines);															// 라인 수에 따른 점수 계산 (0~4줄)
	static Metrics CalculateMetrics(const map_size board[BoardState::maxHeight][BoardState::width]);	// row 0 = 바닥, row 0~19만 평가 대상 (row 20~22는 상단 여백)

	void Reset();
	int GetScore() const { return score.load(); }

	// 조각이 고정되고 줄까지 지워진 보드에 대한 점수 변화량
	int PlaceScore(const map_size board[BoardState::maxHeight][BoardState::width], int linesCleared, bool usedHold) const;

	// PlaceScore 결과를 실제 게임 점수에 누적
	void ApplyScore(const map_size board[BoardState::maxHeight][BoardState::width], int linesCleared, bool usedHold);

private:
	std::atomic<int> score{ 0 };

	static constexpr int lineScores[5] = { 0, 100, 300, 500, 800 };

	static constexpr int aggregateHeightWeight = 1;
	static constexpr int holesWeight = 10;
	static constexpr int bumpinessWeight = 1;
	static constexpr int usedHoldWeight = 5;
};
