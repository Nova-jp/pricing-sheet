"""分析のデータの読み出し(Neon・LSEG・手元のキャッシュ)。

外部への接続はここにだけ置く。engine/ は会社PCの SQLite(data/historical.db)だけを読み、
Neon・LSEG検索には繋がない(会社PCからは繋がらないため)。
"""
