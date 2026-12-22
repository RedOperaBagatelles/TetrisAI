#include "PiecePlacementExplorer.h"

#include "Core/Tetris.h"
#include "Core/BoardState.h"
#include "Core/Pieces/Piece.h"
#include "Core/Pieces/IPiece.h"
#include "Core/Pieces/JPiece.h"
#include "Core/Pieces/LPiece.h"
#include "Core/Pieces/OPiece.h"
#include "Core/Pieces/SPiece.h"
#include "Core/Pieces/TPiece.h"
#include "Core/Pieces/ZPiece.h"
#include "Core/AI/AIInput.h"
#include "Core/Score/ScoreManager.h"

#include <algorithm>
#include <array>
#include <cstdint>
#include <deque>
#include <memory>
#include <utility>
#include <vector>

namespace
{
	// 조각이 차지하는 4칸의 상대 보드 좌표
	struct PieceBoardCell
	{
		std::uint8_t count = 0;
		std::int8_t dx[4] = {};
		std::int8_t dy[4] = {};
	};

	using PieceBoardCellTable = std::array<std::array<PieceBoardCell, 4>, static_cast<std::size_t>(PieceType::Count)>;

	// 상태를 32비트 정수 키로 인코딩
	inline std::uint32_t EncodeState(bool useKeyFromHold, PieceType piece, const Position& position, low_uint rotation, PieceType holdPiece, bool hasUsedHold, bool isPlaced)
	{
		// (x, y, 조각 종류, 회전) → 24비트 키
		std::uint32_t key = static_cast<std::uint8_t>(position.x + 128);	// x, y는 부호 있는 8비트라 +128로 편향
		key = (key << 8) | static_cast<std::uint8_t>(position.y + 128);
		key = (key << 4) | (static_cast<std::uint32_t>(piece) & 0xF);
		key = (key << 2) | (static_cast<std::uint32_t>(rotation) & 0x3);

		// 홀드 관련 정보까지 포함할지 여부에 따라 키를 확장
		if (useKeyFromHold)
		{
			key = (key << 4) | (static_cast<std::uint32_t>(holdPiece) & 0xF);
			key = (key << 1) | (hasUsedHold ? 1u : 0u);
			key = (key << 1) | (isPlaced ? 1u : 0u);
		}

		// 홀드 관련 정보를 제외하면 (x, y, 조각 종류, 회전)만으로 키를 구성
		else
			key = (key << 1) | (hasUsedHold ? 1u : 0u);

		return key;
	}

	// 세대 스탬프 기반 개방 주소 해시 집합.
	// 매 BFS마다 전체를 0으로 채우지 않고 세대 값만 올려 초기화 비용을 없앤다.
	class GenerationHashSet
	{
	public:
		explicit GenerationHashSet(std::size_t capacity) : keys(capacity, 0), stamps(capacity, 0), mask(capacity - 1) {}

		void Begin()
		{
			if (++generation == 0)
			{
				std::fill(stamps.begin(), stamps.end(), 0);
				generation = 1;
			}
		}

		bool Insert(std::uint32_t key)
		{
			std::size_t index = (static_cast<std::uint64_t>(key) * 2654435761u) & mask;

			// 용량이 충분히 크지만, 만에 하나 가득 찼을 때 무한 루프에 빠지지 않도록 상한을 둔다.
			for (std::size_t probes = 0; probes <= mask; ++probes)
			{
				if (stamps[index] != generation)
				{
					stamps[index] = generation;
					keys[index] = key;
					return true;
				}

				if (keys[index] == key)
					return false;

				index = (index + 1) & mask;
			}

			return false;
		}

	private:
		std::vector<std::uint32_t> keys;
		std::vector<std::uint32_t> stamps;
		std::uint32_t generation = 0;
		std::size_t mask;
	};
}

std::vector<PiecePlacement> PiecePlacementExplorer::GetAllPossiblePlacements(Tetris& tetris)
{
	// (조각, 회전) → 점유 칸 오프셋 테이블 (최초 1회만 만듬)
	static const PieceBoardCellTable cellTable = []
	{
		PieceBoardCellTable table{};

		for (int type = 0; type < static_cast<int>(PieceType::Count); ++type)
		{
			const auto& shape = GetShape(static_cast<PieceType>(type));

			for (int rotation = 0; rotation < 4; ++rotation)
			{
				PieceBoardCell& entry = table[type][rotation];

				for (int row = 0; row < 4; ++row)
				{
					for (int col = 0; col < 4; ++col)
					{
						if (shape[rotation][row][col] == 0)
							continue;

						entry.dx[entry.count] = static_cast<std::int8_t>(col);
						entry.dy[entry.count] = static_cast<std::int8_t>(row);
						entry.count++;
					}
				}
			}
		}

		return table;
	}();

	std::shared_ptr<Piece> currentPiece = tetris.GetCurrentPiece();

	// 탐색을 위한 초기 상태 설정
	State start;
	start.currentPiece = currentPiece->GetPieceType();
	start.position = currentPiece->GetPosition();
	start.rotation = currentPiece->GetRotation();
	start.holdPiece = tetris.GetHoldPieceType();
	start.hasUsedHold = tetris.HasUsedHold();

	// 홀드 슬롯이 비어 있을 때 꺼낼 다음 조각. BFS는 큐를 진행시키지 않으므로 반복해서 GetNextPieces()를 호출(공유 뮤텍스 + deque 복사)하지 않고 한 번만 읽어 재사용
	PieceType nextPieceType = PieceType::None;
	bool hasNextPiece = false;
	{
		const std::deque<PieceType> nextPieces = tetris.GetNextPieces();

		if (!nextPieces.empty())
		{
			nextPieceType = nextPieces.front();
			hasNextPiece = true;
		}
	}

	// 현재 조각은 보드에 그려져 있으므로, 시작 위치의 조각을 한 번만 지운 "깨끗한" 보드를 만들어 둔다.
	// 이후 모든 상태 검사는 이 보드를 사용하므로 상태마다 자기 자신과의 충돌을 따로 배제할 필요가 없다.
	map_size cleanBoard[BoardState::maxHeight][BoardState::width];
	BoardState::CopyBoard(cleanBoard, tetris.GetBoard());

	{
		const PieceBoardCell& startCells = cellTable[static_cast<int>(start.currentPiece)][start.rotation & 0x3];

		for (int k = 0; k < startCells.count; ++k)
		{
			const int boardX = start.position.x + startCells.dx[k];
			const int boardY = BoardState::maxHeight - (start.position.y + startCells.dy[k] + 1);

			if (boardX < 0 || boardX >= BoardState::width || boardY < 0 || boardY >= BoardState::maxHeight)
				continue;

			cleanBoard[boardY][boardX] = 0;
		}
	}

	// 깨끗한 보드 위에서 해당 상태의 조각이 충돌 없이 존재할 수 있는지 확인한다.
	const auto isValid = [&](const State& state) -> bool
	{
		// 원본 IsValidState와 동일하게 조각이 None이면 유효하지 않다.
		if (state.currentPiece == PieceType::None)
			return false;

		const PieceBoardCell& cells = cellTable[static_cast<int>(state.currentPiece)][state.rotation & 0x3];

		for (int k = 0; k < cells.count; ++k)
		{
			const int x = state.position.x + cells.dx[k];
			const int y = state.position.y + cells.dy[k];

			if (x < 0 || x >= Tetris::width || y < 0 || y > Tetris::height + Tetris::topMarginBlock)
				return false;

			if (cleanBoard[Tetris::maxHeight - (y + 1)][x])
				return false;
		}

		return true;
	};

	// 같은 (위치, 회전, 조각 종류, 홀드 여부) 결과는 최단 경로만 남기기 위한 집합
	// visited : 탐색 중 방문한 상태, placed : 이미 결과로 수집한 최종 배치
	static thread_local GenerationHashSet visited(1u << 17);
	static thread_local GenerationHashSet placed(1u << 13);
	static thread_local std::vector<Node> nodes;

	visited.Begin();
	placed.Begin();

	nodes.clear();

	if (nodes.capacity() < 8192)
		nodes.reserve(8192);

	std::vector<PiecePlacement> results;
	results.reserve(256);

	nodes.push_back(Node{ start, -1, AIAction::None });
	visited.Insert(EncodeState(true, start.currentPiece, start.position, start.rotation,
	                           start.holdPiece, start.hasUsedHold, start.isPlaced));

	constexpr AIAction actions[] = { AIAction::MoveLeft, AIAction::MoveRight, AIAction::MoveDown, AIAction::RotateClockwise, AIAction::RotateCounterClockwise, AIAction::Holding, AIAction::HardDrop };

	for (std::size_t head = 0; head < nodes.size(); ++head)
	{
		const int currentIndex = static_cast<int>(head);
		const State current = nodes[head].state;

		// 하드 드랍으로 조각이 고정된 상태는 더 이상 탐색하지 않고 결과로만 수집
		if (current.isPlaced)
		{
			// 같은 (위치, 회전, 조각 종류, 홀드 여부) 결과는 최단 경로만 남김
			if (placed.Insert(EncodeState(false, current.currentPiece, current.position, current.rotation,
			                              current.holdPiece, current.hasUsedHold, current.isPlaced)))
			{
				// 깨끗한 보드에 최종 조각을 찍은 뒤 줄을 지운 보드로 점수 계산
				map_size boardAfter[BoardState::maxHeight][BoardState::width];
				BoardState::CopyBoard(boardAfter, cleanBoard);
				ApplyPiece(boardAfter, current.currentPiece, current.position, current.rotation, false);
				const int linesCleared = BoardState::ClearFullLines(boardAfter);

				PiecePlacement placement;
				placement.position = current.position;
				placement.rotation = current.rotation;
				placement.pieceType = current.currentPiece;
				placement.usedHold = current.hasUsedHold;
				placement.score = tetris.GetScoreManager().PlaceScore(boardAfter, linesCleared, current.hasUsedHold);
				placement.actions = BuildActions(nodes, currentIndex);

				results.push_back(std::move(placement));
			}

			continue;
		}

		for (const AIAction action : actions)
		{
			State nextState = current;

			switch (action)
			{
				case AIAction::MoveLeft:
					nextState.position.x--;
					break;

				case AIAction::MoveRight:
					nextState.position.x++;
					break;

				case AIAction::MoveDown:
					nextState.position.y++;
					break;

				case AIAction::RotateClockwise:
				case AIAction::RotateCounterClockwise:
				{
					const low_uint nextRotation = (nextState.rotation + (action == AIAction::RotateClockwise ? 1 : 3)) % 4;
					const Position* kicks = Piece::GetKick(nextState.currentPiece, nextState.rotation, nextRotation);
					bool isRotated = false;

					// 게임과 동일하게 킥 데이터를 순서대로 시도해 처음 성공한 킥만 적용
					for (low_uint k = 0; k < 5; k++)
					{
						State kicked = nextState;
						kicked.rotation = nextRotation;
						kicked.position.x += kicks[k].x;
						kicked.position.y += kicks[k].y;

						if (isValid(kicked))
						{
							nextState = kicked;
							isRotated = true;
							break;
						}
					}

					// 모든 킥이 실패하면 회전할 수 없는 상태이므로 다음 액션으로 넘어감
					if (!isRotated)
						continue;

					break;
				}

				case AIAction::Holding:
				{
					if (nextState.hasUsedHold)
						continue;	// 이미 홀드를 사용했으면 무시

					// 홀드 슬롯이 비어 있으면 게임과 동일하게 다음 조각을 꺼내어 스폰
					if (nextState.holdPiece == PieceType::None && !hasNextPiece)
						continue;

					const PieceType swappedOut = nextState.currentPiece;

					nextState.currentPiece = (nextState.holdPiece == PieceType::None)
						? nextPieceType
						: nextState.holdPiece;

					nextState.holdPiece = swappedOut;
					nextState.hasUsedHold = true;
					nextState.rotation = 0;
					nextState.position = GetSpawnPosition(nextState.currentPiece);

					break;
				}

				case AIAction::HardDrop:
				{
					// 조각이 더 이상 아래로 내려갈 수 없을 때까지 이동한 위치가 하드 드랍 결과
					for (;;)
					{
						State below = nextState;
						below.position.y++;

						if (!isValid(below))
							break;

						nextState = below;
					}

					nextState.isPlaced = true;
					break;
				}
			}

			// 액션을 수행할 수 없는 상태라면 큐에 넣지 않음
			if (!isValid(nextState))
				continue;

			// 이미 방문한 상태인지 확인
			if (visited.Insert(EncodeState(true, nextState.currentPiece, nextState.position, nextState.rotation,
			                               nextState.holdPiece, nextState.hasUsedHold, nextState.isPlaced)))
			{
				nodes.push_back(Node{ nextState, currentIndex, action });
			}
		}
	}

	return results;
}

void PiecePlacementExplorer::ApplyPiece(map_size board[BoardState::maxHeight][BoardState::width], PieceType type, const Position& position, low_uint rotation, bool erase)
{
	// 조각이 None, Ghost, Count 중 하나라면 무시
	if (type == PieceType::None || type == PieceType::Ghost || type == PieceType::Count)
		return;

	const auto& shape = GetShape(type);

	for (int sy = 0; sy < 4; sy++)
	{
		for (int sx = 0; sx < 4; sx++)
		{
			if (shape[rotation][sy][sx] == 0)
				continue;

			const int boardX = static_cast<int>(position.x) + sx;
			const int boardY = BoardState::maxHeight - (static_cast<int>(position.y) + sy + 1);

			if (boardX < 0 || boardX >= BoardState::width || boardY < 0 || boardY >= BoardState::maxHeight)
				continue;

			board[boardY][boardX] = erase ? 0 : static_cast<map_size>(static_cast<int>(type));
		}
	}
}

const low_uint(&PiecePlacementExplorer::GetShape(PieceType type))[4][4][4]
{
	switch (type)
	{
		case PieceType::I: return IPiece::GetStaticShape();
		case PieceType::J: return JPiece::GetStaticShape();
		case PieceType::L: return LPiece::GetStaticShape();
		case PieceType::O: return OPiece::GetStaticShape();
		case PieceType::S: return SPiece::GetStaticShape();
		case PieceType::T: return TPiece::GetStaticShape();
		case PieceType::Z: return ZPiece::GetStaticShape();

		default:
		{
			static constexpr low_uint emptyShape[4][4][4] = {};
			return emptyShape;
		}
	}
}

Position PiecePlacementExplorer::GetSpawnPosition(PieceType type)
{
	// 조각 생성자와 동일한 초기 위치 유지 (O, S는 x = 4, 나머지는 x = 3)
	if (type == PieceType::O || type == PieceType::S)
		return { 4, 0 };

	return { 3, 0 };
}

std::vector<AIAction> PiecePlacementExplorer::BuildActions(const std::vector<Node>& nodes, int index)
{
	std::vector<AIAction> actions;

	for (int i = index; i > 0; i = nodes[i].parent)
		actions.push_back(nodes[i].action);

	std::reverse(actions.begin(), actions.end());

	return actions;
}
