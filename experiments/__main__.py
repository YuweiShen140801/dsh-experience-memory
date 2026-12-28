"""查询 PEM 实验编号、旧称、代码与报告。不会导入或执行实验脚本。"""
import argparse
from pathlib import Path
import re

INDEX = Path(__file__).resolve().parents[1] / "EXPERIMENTS.md"


DIRECTIONS = {"E1": "经验提取", "E2": "经验召回", "E3": "经验迁移"}


def catalog():
    for line in INDEX.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| E"):
            continue
        code, title, aliases, scripts, reports = map(str.strip, line.strip("|").split("|"))
        paths = re.findall(r"\]\(([^)]+)\)", scripts + reports)
        yield code, title, aliases.split("、"), paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", nargs="*", help="方向、编号、中文名、旧称或脚本名")
    query = " ".join(parser.parse_args().name).casefold()
    query = next((key.lower() for key, name in DIRECTIONS.items() if query == name), query)
    found = False
    previous = None
    for code, title, aliases, paths in catalog():
        names = [code, code[:2], title, *aliases, *(Path(p).name for p in paths)]
        if query and query not in (s.casefold() for s in names) and query not in title.casefold():
            continue
        found = True
        if code[:2] != previous:
            previous = code[:2]
            print(previous, DIRECTIONS[previous])
        print(" ", code, title)
        if query and query != code[:2].casefold():
            print("  旧称", " / ".join(aliases))
            for path in paths:
                print(" ", path)
    if not found:
        parser.error("查无此实验。省略参数查看全部编号。")


if __name__ == "__main__":
    main()
