#!/usr/bin/env bash
# Syntax-check every tool without running any of them.
#
# Most tools in bin/ start with a two-line sh/Python polyglot header, so the file
# extension says nothing. A file whose second line is that header, or that ends in
# .py, or that starts with a python3 shebang, is compiled as Python. Any other file
# with an sh or bash shebang is checked with `bash -n`. Nothing is executed.
set -u
PY="${PYTHON:-python3}"
py=0; sh=0; bad=0
for f in bin/* tests/*.sh .github/*.sh; do
  [ -f "$f" ] || continue
  first=$(sed -n 1p "$f"); second=$(sed -n 2p "$f")
  kind=skip
  case "$f" in
    *.py) kind=py ;;
    *)
      case "$second" in
        "''''exec"*) kind=py ;;
        *)
          case "$first" in
            '#!/usr/bin/env python3'*) kind=py ;;
            '#!/bin/sh'*|'#!/bin/bash'*|'#!/usr/bin/env bash'*) kind=sh ;;
          esac ;;
      esac ;;
  esac
  if [ "$kind" = py ]; then
    py=$((py+1))
    "$PY" -c 'import sys; compile(open(sys.argv[1], encoding="utf-8").read(), sys.argv[1], "exec")' "$f" \
      || { bad=$((bad+1)); echo "SYNTAX  $f"; }
  elif [ "$kind" = sh ]; then
    sh=$((sh+1))
    bash -n "$f" || { bad=$((bad+1)); echo "SYNTAX  $f"; }
  fi
done
echo "syntax: $py Python, $sh shell, $bad failed"
[ "$py" -gt 0 ] && [ "$bad" -eq 0 ]
