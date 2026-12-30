
import faulthandler, sys, runpy, os
faulthandler.dump_traceback_later(20, repeat=True, exit=False)
sys.argv = ["archive_recorder.py", "--unarchived-only", "--apply"]
runpy.run_path(r"D:\Danmakus\archive_recorder.py", run_name="__main__")
