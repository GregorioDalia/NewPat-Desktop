#!/bin/sh
set -u
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P) || exit 1
resources='/Applications/NewPat.app/Contents/Resources'
python="$resources/python/bin/python3.12"
if [ -x "$python" ]; then
    "$python" -I -B -X utf8 -u "$here/avvia_kit.py" --app "$resources/app" "$@"
    status=$?
else
    printf '%s\n' 'Installa il PKG NewPat per Apple Silicon della stessa build del kit, poi riapri il collaudo.'
    status=2
fi
if [ -t 0 ]; then
    printf '\nPremi Invio per chiudere.\n'
    read -r answer || :
fi
exit "$status"
