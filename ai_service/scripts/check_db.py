import pathlib
import sqlite3

# 用脚本自身位置定位，避免依赖某个旧副本的绝对路径（health/ 已归档）
_DB = pathlib.Path(__file__).resolve().parent.parent / "data" / "food.db"
conn = sqlite3.connect(str(_DB))
cursor = conn.cursor()

cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
tables = cursor.fetchall()
print("数据库表:", [t[0] for t in tables])

for table in tables:
    cursor.execute(f"PRAGMA table_info({table[0]})")
    columns = cursor.fetchall()
    print(f"\n表 {table[0]} 的列:")
    for col in columns:
        print(f"  {col[1]} ({col[2]})")

conn.close()