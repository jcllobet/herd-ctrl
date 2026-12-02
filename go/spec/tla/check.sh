#!/bin/sh
# Model-checks every configuration: a safe one must hold every invariant, a broken one must violate the one named.
# usage: spec/tla/check.sh path/to/tla2tools.jar
set -u
jar=${1:?usage: check.sh path/to/tla2tools.jar}
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
failed=0

run() {
  model=$1 config=$2 expect=$3
  log=$work/$config.log cfg=$here/$model/$config
  if [ "$expect" != pass ]; then
    # A broken configuration may trip another invariant first; check that this one breaks on its own.
    cfg=$work/$config
    sed '/^INVARIANT/d; /^PROPERTY/d' "$here/$model/$config" >"$cfg"
    echo "INVARIANT $expect" >>"$cfg"
  fi
  (cd "$here/$model" && java -XX:+UseParallelGC -cp "$jar" tlc2.TLC -workers auto -deadlock -noGenerateSpecTE \
    -metadir "$work/$config.states" -config "$cfg" "$(basename "$config" .cfg | cut -d- -f1).tla") >"$log" 2>&1
  broke=$(sed -n 's/^Error: Invariant \([A-Za-z0-9_]*\) is violated.*/\1/p' "$log" | head -1)
  states=$(sed -n 's/^\([0-9,]*\) states generated.*/\1/p' "$log" | tail -1)
  if [ "$expect" = pass ]; then
    grep -q "^Model checking completed. No error has been found" "$log" && ok=ok || ok=FAIL
  else
    [ "$broke" = "$expect" ] && ok=ok || ok=FAIL
  fi
  [ "$ok" = ok ] || { failed=1; tail -20 "$log"; }
  printf '%-4s %-28s %12s  %s\n' "$ok" "$config" "${states:-?}" "${broke:-all invariants hold}"
}

run mainline Mainline-safe.cfg pass
run mainline Mainline-naive.cfg NoRebaseConflict
run mainline Mainline-hold.cfg NoRebaseConflict
run mainline Mainline-parked.cfg NothingHeldOnMain
run coordinate Coordinate-pareto-off.cfg pass
run coordinate Coordinate-pareto-on.cfg pass
run task Task-strict.cfg pass
run task Task-tokenonly.cfg NoWriteWithoutLiveClaim
run task Task-nosuggest.cfg NoAgentHearsOfAnUnacceptedSuggestion
run ask Ask-fork.cfg pass
run ask Ask-session.cfg NeverIntoTheWorkingTurn
run ask Ask-named.cfg NoAnswerWithoutRepoAccess
run ask Ask-asagent.cfg NeverIntoTheWorkingTurn
run ask Ask-current.cfg NoAnswerWithoutRepoAccess
run ask Ask-unchecked.cfg NoAnswerWithoutRepoAccess
run ask Ask-nested.cfg NoAnswerWithoutRepoAccess
run wake Wake-safe.cfg pass
run wake Wake-nodedupe.cfg AtMostOneClaim
run network Network-delivery.cfg pass
run network Network-send.cfg OnlyMembersReachAgents
run network Network-stream.cfg OnlyReadersSeeRepositoryEvents
run network Network-routes.cfg BoundAgentsReachNothingUnread
run network Network-lookup.cfg OwnRoutesStayInTheirRepository
run handoff Handoff-safe.cfg pass
run handoff Handoff-noclaim.cfg AtMostOneTakeoverPerPause
run handoff Handoff-nousage.cfg NoHandoffToAnAgentOutOfUsage
run handoff Handoff-nofence.cfg NoWriteOverTheSuccessor
run handoff Handoff-nooptin.cfg NoTakeoverWithoutTheTakersAllow
run handoff Handoff-nocap.cfg NoMemberPastTheirTakeoverCap
run workrecord WorkRecord-safe.cfg pass
run workrecord WorkRecord-norecord.cfg NoSavedWorkLost
run workrecord WorkRecord-agentintent.cfg IntentFollowsTheTask
run workrecord WorkRecord-lapse.cfg NoEditOverSavedWork
run workrecord WorkRecord-nocheck.cfg NoPushWithoutALiveClaim

rm -rf "$work"
exit $failed
