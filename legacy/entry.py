import sys
if sys.argv[1:3]==["-m","clodex"]:
    from clodex.cli import main
    raise SystemExit(main(sys.argv[3:]))
from terminal_ui import launch
if sys.argv[1:]==["--check"]:
    import runtime, textual, local_chat, obliterated
    from clodex.schemas import compact_schema
    assert compact_schema("plan")
    print("Obliterated CLI",runtime.VERSION,"OK")
else:
    launch()
