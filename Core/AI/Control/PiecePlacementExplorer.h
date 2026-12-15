#pragma once

#include "Core/AI/AIInput.h"
#include "Core/BoardState.h"
#include "Core/Pieces/Piece.h"

#include "Utility/Type.h"

#include <cstdint>
#include <vector>

// AI가 조작할 수 있는 조각의 위치와 회전 상태를 나타내는 구조체
struct PiecePlacement
{
	Position position;				// 놓을 위치의 좌표
	low_uint rotation;				// 놓을 조각의 회전 상태

	PieceType pieceType = PieceType::None;	// 최종적으로 놓이는 조각의 종류 (홀드 시 현재 조각과 달라질 수 있음)
	bool usedHold = false;			// 해당 배치에서 홀드를 사용했는지 여부
	std::int32_t score = 0;			// ScoreManager가 계산한 평가 점수

	std::vector<AIAction> actions;	// 현재 조각을 해당 위치에 놓기 위해 필요한 행동들의 시퀀스
};

// AI가 키보드를 통해서 가능한 모든 조작을 탐색하는 클래스
class PiecePlacementExplorer
{
public:
	PiecePlacementExplorer() = delete;

	static std::vector<PiecePlacement> GetAllPossiblePlacements(class Tetris& tetris);

private:
	// AI가 탐색할 상태를 나타내는 구조체
	struct State
	{
		PieceType currentPiece;
		Position position;
		low_uint rotation;

		PieceType holdPiece;
		bool hasUsedHold;
		bool isPlaced = false;			// 하드 드랍으로 조각이 고정된 상태인지 여부
	};

	struct Node
	{
		State state;

		int parent;
		AIAction action;
	};

	// 보드에 조각을 기록하거나(erase = false) 제거하는(erase = true) 메소드
	static void ApplyPiece(map_size board[BoardState::maxHeight][BoardState::width], PieceType type, const Position& position, low_uint rotation, bool erase);

	// 조각 종류에 해당하는 회전 형태 데이터를 반환하는 메소드
	static const low_uint(&GetShape(PieceType type))[4][4][4];

	// 조각 종류에 해당하는 스폰 위치를 반환하는 메소드
	static Position GetSpawnPosition(PieceType type);

	// 부모 노드들을 따라가면서 해당 노드까지의 액션 시퀀스를 만드는 메소드
	static std::vector<AIAction> BuildActions(const std::vector<Node>& nodes, int index);
};
