"""Prints the Postgres schema (for Neon's SQL editor): python scripts/make_schema.py > schema.sql"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
os.environ.pop("DATABASE_URL", None)
import app as A  # noqa: E402
schema = A.SCHEMA.replace("{PK}", "SERIAL PRIMARY KEY").replace("{REAL}", "DOUBLE PRECISION")
print("-- My Space database schema for Postgres (Neon). Safe to run more than once.")
print("-- The app also creates these tables by itself on first start, so this file is optional.\n")
for stmt in (x.strip() for x in schema.split(";")):
    if stmt:
        print(stmt + ";\n")
