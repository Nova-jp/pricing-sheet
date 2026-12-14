"""分析の手元のデータの置き場所(research/data/、gitignore)。"""

from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
# スワップ: LSEGの引け値から本体と同じ引き方で作ったカーブ(HistoricalStore と同じ形式)
SWAP_DB_PATH = DATA_DIR / "swap.db"
# Neon から書き出した国債・発行量・日銀保有
NEON_DB_PATH = DATA_DIR / "neon.db"
