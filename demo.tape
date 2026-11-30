# demo.tape: vhs recording script for docs/demo.gif
#
# Regenerate with vhs (https://github.com/charmbracelet/vhs), from the repo root:
#     vhs demo.tape
#
# vhs runs these commands in a real shell, so the output is captured live.
# demo/setup.sh builds a small Git checkout (app/) and a one-profile manifest
# in a temp directory. Needs python3 and git.

Output docs/demo.gif

Set Shell "bash"
Set FontSize 17
Set Width 1200
Set Height 560
Set Theme "Dracula"
Set Padding 20
Set TypingSpeed 40ms

Hide
Sleep 3s
Type "cd $(bash demo/setup.sh) && clear" Enter
Sleep 3s
Show

# Beat 1: a clean checkout passes and leaves a receipt.
Type "# Run the checks on the commit that is checked out in app/" Enter
Sleep 800ms
Type "python3 merge_evidence.py --repo demo-app --root app" Enter
Sleep 5s
Type `grep -E '"(status|head|inputs_changed)"' app/.tmp/merge-evidence/*/receipt.json` Enter
Sleep 6s

# Beat 2: an uncommitted edit is refused before any check runs.
Type "clear" Enter
Type "# One uncommitted edit, and it refuses to vouch for the checkout." Enter
Sleep 800ms
Type "echo '# quick fix' >> app/calc.py" Enter
Sleep 1s
Type "python3 merge_evidence.py --repo demo-app --root app" Enter
Sleep 7s
