#!/bin/bash
# Double-click to start PhotoStory on a Mac. The first run sets things up (a minute or two).
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv || { echo "Python 3 is needed: install it from https://www.python.org/downloads/"; read; exit 1; }
fi
# .venv/installed.txt is a copy of the list that was last installed in full. If it's missing (setup was cut
# short) or different (PhotoStory was updated), install again.
if ! cmp -s requirements.txt .venv/installed.txt; then
  echo "Installing what PhotoStory needs..."
  .venv/bin/python -m pip install --upgrade pip >/dev/null
  if .venv/bin/python -m pip install -r requirements.txt; then
    cp requirements.txt .venv/installed.txt
  # An update that couldn't be downloaded needn't stop a copy that already works.
  elif ! .venv/bin/python -c "import PIL, pillow_heif, reportlab, numpy, cv2" 2>/dev/null; then
    echo "Setup failed, see above. Check your internet connection, then start PhotoStory again."; read; exit 1
  fi
fi
.venv/bin/python -m photostory
