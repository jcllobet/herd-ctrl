#!/bin/sh
set -u
here=$(cd "$(dirname "$0")" && pwd)
statechart=${STATECHART:?set STATECHART to the pstack statechart command}
dest=${1:-$(mktemp -d)}
failed=0

run() {
  model=$1 config=$2 view=$3 out=$4 expect=$5
  target=$dest/$model/$out
  rm -rf "$target"
  mkdir -p "$(dirname "$target")"
  (cd "$here" && "$statechart" "$model/$(ls "$here/$model" | grep '\.tla$')" --config "$model/$config" --view "$model/$view" --out "$target") >"$target.log" 2>&1
  states=$(sed -n 's/^TLC reached \([0-9,]*\) states.*/\1/p' "$target/report.md")
  broke=$(sed -n 's/^## \(.*\) breaks$/\1/p' "$target/report.md" | tr '\n' ' ' | sed 's/ $//')
  if [ "$expect" = pass ]; then ok=$([ -z "$broke" ] && echo yes || echo no); else ok=$(echo " $broke " | grep -q " $expect " && echo yes || echo no); fi
  [ "$ok" = yes ] || failed=1
  printf '%-11s %-30s %8s  %-4s %s\n' "$model" "$config" "$states" "$ok" "${broke:-all rules hold}"
}

run mainline Mainline-safe.cfg view.mjs out-safe pass
run mainline Mainline-naive.cfg view.mjs out-naive NoRebaseConflict
run mainline Mainline-hold.cfg view.mjs out-hold NoRebaseConflict
run coordinate Coordinate-pareto-off.cfg view-coordinate.mjs out-off pass
run coordinate Coordinate-pareto-on.cfg view-coordinate.mjs out-on pass
run task Task-strict.cfg view-task.mjs out-strict pass
run task Task-tokenonly.cfg view-task.mjs out-tokenonly NoWriteWithoutLiveClaim
run task Task-nofollow.cfg view-task.mjs out-nofollow NoWriteOnceBoardEndsTheClaim
run task Task-nosuggest.cfg view-task.mjs out-nosuggest NoAgentHearsOfAnUnacceptedSuggestion
run task Task-anyboard.cfg view-task.mjs out-anyboard NoTaskMovedByANonReader
run ask Ask-fork.cfg view-ask.mjs out-fork pass
run ask Ask-session.cfg view-ask.mjs out-session NeverIntoTheWorkingTurn
run ask Ask-named.cfg view-ask.mjs out-named NoAnswerWithoutRepoAccess
run ask Ask-asagent.cfg view-ask.mjs out-asagent NeverIntoTheWorkingTurn
run ask Ask-current.cfg view-ask.mjs out-current NoAnswerWithoutRepoAccess
run ask Ask-unchecked.cfg view-ask.mjs out-unchecked NoAnswerWithoutRepoAccess
run ask Ask-nested.cfg view-ask.mjs out-nested NoAnswerWithoutRepoAccess
run wake Wake-safe.cfg view-wake.mjs out-safe pass
run wake Wake-nodedupe.cfg view-wake.mjs out-nodedupe AtMostOneClaim
run network Network-delivery.cfg view-network.mjs out-delivery pass
run network Network-send.cfg view-network.mjs out-send OnlyMembersReachAgents
run network Network-stream.cfg view-network.mjs out-stream OnlyReadersSeeRepositoryEvents
run network Network-routes.cfg view-network.mjs out-routes BoundAgentsReachNothingUnread
run network Network-lookup.cfg view-network.mjs out-lookup OwnRoutesStayInTheirRepository
run handoff Handoff-safe.cfg view-handoff.mjs out-safe pass
run handoff Handoff-noclaim.cfg view-handoff.mjs out-noclaim AtMostOneTakeoverPerPause
run handoff Handoff-nousage.cfg view-handoff.mjs out-nousage NoHandoffToAnAgentOutOfUsage
run handoff Handoff-nofence.cfg view-handoff.mjs out-nofence NoWriteOverTheSuccessor
run handoff Handoff-nooptin.cfg view-handoff.mjs out-nooptin NoTakeoverWithoutTheTakersAllow
run handoff Handoff-nocap.cfg view-handoff.mjs out-nocap NoMemberPastTheirTakeoverCap
run workrecord WorkRecord-safe.cfg view-workrecord.mjs out-safe pass
run workrecord WorkRecord-norecord.cfg view-workrecord.mjs out-norecord NoSavedWorkLost
run workrecord WorkRecord-agentintent.cfg view-workrecord.mjs out-agentintent IntentFollowsTheTask
run workrecord WorkRecord-lapse.cfg view-workrecord.mjs out-lapse NoEditOverSavedWork
run workrecord WorkRecord-nocheck.cfg view-workrecord.mjs out-nocheck NoPushWithoutALiveClaim

echo "results in $dest"
exit $failed
