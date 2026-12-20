#include "ScoreManager.h"

#include <cstdlib>

constexpr int ScoreManager::lineScores[5];

void ScoreManager::Reset()
{
	score.store(0);
}

constexpr int ScoreManager::LineScore(int lines)
{
	return (lines >= 0 && lines <= 4) ? lineScores[lines] : 0;
}

ScoreManager::Metrics ScoreManager::CalculateMetrics(const map_size board[BoardState::maxHeight][BoardState::width])
{
	Metrics metrics;
	int columnHeights[BoardState::width] = {};

	for (int col = 0; col < BoardState::width; col++)
	{
		// 바닥(row 0)부터 연속으로 채워진 칸 수
		int height = 0;

		while (height < BoardState::height && board[height][col] != 0)
			height++;

		columnHeights[col] = height;
		metrics.aggregateHeight += height;

		// 위쪽에 블록이 있으면서 아래쪽이 빈 칸이면 구멍 (동공)
		// 아래→위로 세면 기둥 위의 빈 공간까지 구멍으로 잡혀 천장까지 채우려는 잘못된 유인이 생긴다.
		bool hasBlockAbove = false;

		for (int row = BoardState::height - 1; row >= 0; row--)
		{
			if (board[row][col] != 0)
				hasBlockAbove = true;

			else if (hasBlockAbove)
				metrics.holes++;
		}
	}

	// 인접한 열 높이 차이의 합 (표면이 울퉁불퉁할수록 큰 값)
	for (int col = 1; col < BoardState::width; col++)
		metrics.bumpiness += std::abs(columnHeights[col] - columnHeights[col - 1]);

	return metrics;
}

int ScoreManager::PlaceScore(const map_size board[BoardState::maxHeight][BoardState::width], int linesCleared, bool usedHold) const
{
	const Metrics metrics = CalculateMetrics(board);

	return LineScore(linesCleared)
	     - aggregateHeightWeight * metrics.aggregateHeight
	     - holesWeight * metrics.holes
	     - bumpinessWeight * metrics.bumpiness
	     - (usedHold ? usedHoldWeight : 0);
}

void ScoreManager::ApplyScore(const map_size board[BoardState::maxHeight][BoardState::width], int linesCleared, bool usedHold)
{
	score.fetch_add(PlaceScore(board, linesCleared, usedHold));
}
