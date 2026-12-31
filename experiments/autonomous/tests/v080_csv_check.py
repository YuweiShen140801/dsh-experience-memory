"""Offline external checker fixture. Invoked only with lab-owned, synthetic files."""
import csv
from hashlib import sha256
import json
from pathlib import Path
import sys


def main(target,suite):
    if suite!='import-v1':
        raise ValueError('unknown contract')
    content = Path(target).read_bytes()
    delimiter = json.loads(content)['delimiter']
    with Path('transactions.csv').open(newline='') as f:
        rows = list(csv.DictReader(f,delimiter=delimiter))
    checks = dict(columns=all(set(r)=={'id','amount'} for r in rows) and bool(rows),
                  values=[r.get('amount') for r in rows]==['3','7'])
    print(json.dumps(dict(target=target,suite=suite,revision=sha256(content).hexdigest(),
                          checks={k:'pass' if v else 'fail' for k,v in checks.items()})))


if __name__=='__main__':
    main(*sys.argv[1:])
