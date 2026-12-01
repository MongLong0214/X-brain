#!/bin/sh
exec /usr/bin/env python3 "$(dirname "$(readlink -f "$0")")/xb.py" "$@"
