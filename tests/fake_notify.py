"""A stand-in for notify-send: appends `title<TAB>body` to the file in argv[1]."""

import sys

with open(sys.argv[1], "a", encoding="utf-8") as target:
    target.write(f"{sys.argv[2]}\t{sys.argv[3]}\n")
