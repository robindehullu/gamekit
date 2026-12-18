#!/bin/bash
# game-wrap.sh <env-file> %command%   generic Steam launch wrapper: the env file decides the variant for each launch
# (MangoHud logging, Proton variables, WRAP="gamemoderun"...), so launch options never change between benchmark runs.
# No env file = plain launch, so it is harmless for normal play.
f=$1; shift; WRAP=""
[ -f "$f" ] && . "$f"
exec $WRAP "$@"
