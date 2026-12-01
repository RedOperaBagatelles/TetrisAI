#include "BoardState.h"

BoardState::BoardState()
{
	Reset();
}

void BoardState::CopyBoard(map_size to[maxHeight][width], const map_size from[maxHeight][width])
{
	for (int row = 0; row < maxHeight; row++)
	{
		for (int col = 0; col < width; col++)
			to[row][col] = from[row][col];
	}
}

int BoardState::ClearFullLines(map_size board[maxHeight][width])
{
	int linesRemoved = 0;
	
	// 보드의 아래쪽부터 위쪽으로 탐색하면서 줄이 가득 찬 경우 제거하고, 그 위의 줄들을 한 칸씩 아래로 이동
	for (int i = 0; i < height; i++)
	{
		bool isFull = true;

		for (int j = 0; j < width; j++)
		{
			if (board[i][j] == 0)
			{
				isFull = false;
				break;
			}
		}

		if (isFull)
		{
			linesRemoved++;
			continue;
		}

		if (linesRemoved > 0)
		{
			for (int j = 0; j < width; j++)
				board[i - linesRemoved][j] = board[i][j];
		}
	}

	if (linesRemoved > 0)
	{
		for (int i = height - linesRemoved; i < height; i++)
		{
			for (int j = 0; j < width; j++)
				board[i][j] = 0;
		}
	}

	return linesRemoved;
}

void BoardState::Reset()
{
	for (int row = 0; row < maxHeight; row++)
	{
		for (int col = 0; col < width; col++)
			board[row][col] = 0;
	}

	lineClearCount = 0;
	piecesPlaceCount = 0;
	boardHeight = 0;
}

int BoardState::GetLineClearCount() const
{
	return lineClearCount;
}

int BoardState::GetPiecesPlaceCount() const
{
	return piecesPlaceCount;
}

int BoardState::GetBoardHeight() const
{
	return boardHeight;
}

void BoardState::AddLineClearCount(int count)
{
	if (count <= 0)
		return;

	lineClearCount += count;
}

void BoardState::RecordPiecePlaced()
{
	piecesPlaceCount++;
}

void BoardState::RecalculateBoardHeight()
{
	boardHeight = 0;

	for (int row = 0; row < height; row++)
	{
		bool occupied = false;

		for (int col = 0; col < width; col++)
		{
			if (board[row][col] != 0)
			{
				occupied = true;
				break;
			}
		}

		if (occupied)
			boardHeight = height - row;
	}
}

map_size(*BoardState::GetBoard())[width]
{
	return board;
}
