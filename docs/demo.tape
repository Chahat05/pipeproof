# Record the README GIF with vhs (https://github.com/charmbracelet/vhs):  vhs docs/demo.tape
Output docs/assets/demo.gif
Set FontSize 15
Set Width 1200
Set Height 720
Set Theme "Dracula"
Type "cat skills/sql-reviewer/examples/revenue_by_month.sql" Enter
Sleep 3s
Type "python3 skills/sql-reviewer/scripts/sql_review.py skills/sql-reviewer/examples/revenue_by_month.sql | head -16" Enter
Sleep 6s
Type "cat skills/sql-reviewer/examples/README.md | sed -n 6,11p" Enter
Sleep 6s
