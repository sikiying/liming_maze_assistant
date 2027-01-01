"""Shared frozen entry for the manager, account workers and proxy subprocesses."""
import multiprocessing
import runpy
import sys


def dispatch():
    # Divert spawned OCR workers before importing either desktop application.
    multiprocessing.freeze_support()
    if not sys.argv[1:] or sys.argv[1:] == ['--manager-runtime-check']:
        if sys.argv[1:]:
            sys.argv[1] = '--runtime-check'
        from multi_account_manager_app import run_entry
        return run_entry()
    runpy.run_module('liming_maze_assistant', run_name='__main__', alter_sys=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(dispatch())
