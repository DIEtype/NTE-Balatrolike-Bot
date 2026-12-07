"""Card names and guide labels consumed by the experimental shop recognizer."""
import json
from pathlib import Path

TABLES = Path(__file__).resolve().parents[1] / "execution/trainer/model/data/ntedata-608116"
ROWS = json.loads((TABLES / "DT_JokerCards.json").read_bytes())[0]["Rows"]
ROWS_BY_NAME = {row["Common"]["DisplayName"].get("SourceString", card): card for card, row in ROWS.items()}

VOUCHERS = set("初级采购 特级采购 商店供应点 城市供应链 老店主顾 黑卡会员 概率学入门 概率学研究 按息取酬 生生不息".split())
MANUAL = {"兄弟会","欢迎您再来","理财顾问","冰淇淋","短期热潮","工资帽","精致生活","城市灯光秀"}
