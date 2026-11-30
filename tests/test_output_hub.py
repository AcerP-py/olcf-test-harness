import inspect
import io
import logging
import re
import sys
import threading

import pytest

from oth.libraries.output_hub import oh
from oth.libraries.output_hub.logging import Formatter
from oth.libraries.output_hub.terminal import is_terminal

# ----------------------------------------------------------------------------
# Printing
# ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "output_level, printed",
    [
        ("", ""),
        ("V", "v\n"),
        ("VV", "v\nvv\n"),
        ("VVV", "v\nvv\nvvv\n"),
        ("vv", "v\nvv\n"),  # case does not matter
    ],
)
def test_print_levels(capsys, output_level, printed):
    oh.configure(output_level=output_level)
    oh.print_v("v")
    oh.print_vv("vv")
    oh.print_vvv("vvv")
    assert capsys.readouterr().out == printed


def test_print_always_prints(capsys):
    oh.configure(output_level="")
    oh.print("always")
    assert capsys.readouterr().out == "always\n"


class Terminal(io.StringIO):
    def isatty(self):
        return True


def test_print_is_colored_only_on_a_terminal(capsys, monkeypatch):
    oh.print("plain")  # captured output is not a terminal
    assert capsys.readouterr().out == "plain\n"

    terminal = Terminal()
    monkeypatch.setattr(sys, "stdout", terminal)
    oh.print("colored")
    assert terminal.getvalue() == "\033[1;34mcolored\033[0m\n"


def test_is_terminal():
    assert is_terminal(Terminal())
    assert not is_terminal(io.StringIO())
    assert not is_terminal(object())  # no isatty

    closed = io.StringIO()
    closed.close()
    assert not is_terminal(closed)


# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------


def test_configure_changes_only_what_is_given(make_config, tmp_path):
    make_config({"OTHCTL_LOG_LEVEL": "INFO"})  # a loaded config does not interfere
    oh.configure(
        log_file=str(tmp_path / "a.log"),
        console_log_level="ERROR",
        file_log_level="DEBUG",
        output_level="V",
    )

    oh.configure(output_level="VV")
    assert oh.output_level == "VV"
    assert oh.console_log_level == "ERROR"
    assert oh.file_log_level == "DEBUG"
    assert oh.log_file == str(tmp_path / "a.log")

    oh.configure(console_log_level="warning")  # case does not matter
    assert oh.console_log_level == "WARNING"
    assert oh.output_level == "VV"


def test_configure_log_file_none_stops_logging_to_a_file(tmp_path):
    log_file = tmp_path / "main.log"
    oh.configure(log_file=str(log_file), file_log_level="DEBUG")
    oh.log_error("written")
    oh.configure(log_file=None)
    oh.log_error("not written")

    assert oh.log_file is None
    logged = log_file.read_text()
    assert "written" in logged
    assert "not written" not in logged


@pytest.mark.parametrize(
    "valid, invalid",
    [
        ({"output_level": "VV"}, {"console_log_level": "LOUD"}),
        ({"output_level": "VV"}, {"file_log_level": "LOUD"}),
        ({"console_log_level": "DEBUG"}, {"output_level": "LOUD"}),
    ],
)
def test_configure_rejects_invalid_values_without_changing_anything(valid, invalid):
    oh.configure(console_log_level="ERROR", file_log_level="INFO", output_level="V")

    with pytest.raises(ValueError):
        oh.configure(**valid, **invalid)

    assert oh.console_log_level == "ERROR"
    assert oh.file_log_level == "INFO"
    assert oh.output_level == "V"


def test_configure_from_config(make_config, tmp_path):
    cfg = make_config(
        {
            "OTHCTL_LOG_LEVEL": "info",
            "OTHCTL_FILE_LOG_LEVEL": "ERROR",
            "OTHCTL_OUTPUT_LEVEL": "vv",
            "OTHCTL_LOG_FILE": str(tmp_path / "main.log"),
        }
    )
    oh.configure_from_config(cfg)

    assert oh.console_log_level == "INFO"  # falls back to the config's log_level
    assert oh.file_log_level == "ERROR"
    assert oh.output_level == "VV"
    assert oh.log_file == str(tmp_path / "main.log")


def test_configure_from_config_prefers_specific_levels_and_keeps_the_log_file(
    make_config, tmp_path
):
    oh.configure(log_file=str(tmp_path / "set_earlier.log"))
    cfg = make_config({"OTHCTL_LOG_LEVEL": "info", "OTHCTL_CONSOLE_LOG_LEVEL": "ERROR"})
    oh.configure_from_config(cfg)

    assert oh.console_log_level == "ERROR"
    assert oh.file_log_level == "INFO"
    assert oh.log_file == str(tmp_path / "set_earlier.log")  # the config has none


def test_relative_log_file_stays_put_after_chdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    oh.configure(log_file="main.log", file_log_level="INFO")

    (tmp_path / "sub").mkdir()
    monkeypatch.chdir(tmp_path / "sub")
    oh.configure(console_log_level="ERROR")  # recreates the handlers
    oh.log_error("stays in the first file")

    assert "stays in the first file" in (tmp_path / "main.log").read_text()
    assert not (tmp_path / "sub" / "main.log").exists()


# ----------------------------------------------------------------------------
# Logging
# ----------------------------------------------------------------------------


def test_the_hub_itself_logs_everything(caplog):
    oh.configure(console_log_level="CRITICAL")
    oh.log_debug("d")
    oh.log_info("i")
    oh.log_warning("w")
    oh.log_error("e")
    oh.log_critical("c")

    records = [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "oth"]
    assert records == [
        ("DEBUG", "d"),
        ("INFO", "i"),
        ("WARNING", "w"),
        ("ERROR", "e"),
        ("CRITICAL", "c"),
    ]


def test_console_level_filters(capsys):
    oh.configure(console_log_level="ERROR")
    oh.log_warning("quiet")
    oh.log_error("loud")

    err = capsys.readouterr().err
    assert "loud" in err
    assert "quiet" not in err


def test_file_level_filters(tmp_path):
    log_file = tmp_path / "main.log"
    oh.configure(log_file=str(log_file), file_log_level="ERROR")
    oh.log_warning("quiet")
    oh.log_error("loud")

    logged = log_file.read_text()
    assert "loud" in logged
    assert "quiet" not in logged


def test_log_format(tmp_path):
    log_file = tmp_path / "run.log"
    with oh.log_to(str(log_file)):
        line = inspect.currentframe().f_lineno + 1
        oh.log_info("where am I")

    assert re.fullmatch(
        r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} \| INFO     \| "
        rf"([\w.]+\.)?test_output_hub:test_log_format:{line} - where am I\n",
        log_file.read_text(),
    )


def test_log_location_is_the_caller_of_the_hub(tmp_path):
    def helper():
        oh.log_info("from a helper")

    log_file = tmp_path / "run.log"
    with oh.log_to(str(log_file)):
        helper()

    assert ":helper:" in log_file.read_text()


def test_console_and_files_have_the_same_format(capsys, tmp_path):
    log_file = tmp_path / "run.log"
    oh.configure(console_log_level="WARNING")
    with oh.log_to(str(log_file)):
        oh.log_warning("look here")

    console = capsys.readouterr().err
    assert " | WARNING  | " in console
    assert console.endswith(" - look here\n")
    assert "\033[" not in console  # not a terminal, so no colors
    assert console == log_file.read_text()


def test_colored_format():
    record = logging.LogRecord("oth", logging.ERROR, "x.py", 7, "bad", (), None, "f")
    record.module_name = "oth.x"
    colored = Formatter(colorize=True).format(record)
    plain = Formatter().format(record)

    assert "\033[31m\033[1mERROR   \033[0m" in colored  # level in red, bold
    assert "\033[36moth.x\033[0m:\033[36mf\033[0m:\033[36m7\033[0m" in colored
    assert re.sub(r"\033\[[0-9;]*m", "", colored) == plain


def test_format_handles_records_from_other_loggers():
    record = logging.LogRecord("other", logging.INFO, "y.py", 3, "hi", (), None, "g")
    assert " | other:" not in Formatter().format(record)  # no module_name was set
    assert Formatter().format(record).endswith("| y:g:3 - hi")


def test_exc_info_appends_the_traceback_to_the_entry(tmp_path):
    log_file = tmp_path / "run.log"
    with oh.log_to(str(log_file)):
        try:
            raise ZeroDivisionError("boom")
        except ZeroDivisionError:
            oh.log_error("it failed", exc_info=True)

    logged = log_file.read_text()
    assert " - it failed\nTraceback (most recent call last):" in logged
    assert logged.endswith("ZeroDivisionError: boom\n")


def test_log_files_are_utf8(tmp_path):
    log_file = tmp_path / "run.log"
    with oh.log_to(str(log_file)):
        oh.log_info("über µs")
    assert "über µs" in log_file.read_text(encoding="utf-8")


# --------------------------------------------------
# --------------------------
# log_to
# ----------------------------------------------------------------------------


def test_log_to_writes_a_file_for_this_thread_only(tmp_path):
    log_file = tmp_path / "sub" / "run.log"  # the directory is created

    oh.log_error("before")
    with oh.log_to(str(log_file), "INFO"):
        oh.log_error("inside")
        oh.log_debug("too detailed for the file")

        thread = threading.Thread(target=lambda: oh.log_error("other thread"))
        thread.start()
        thread.join()
    oh.log_error("after")

    logged = log_file.read_text()
    assert "inside" in logged
    assert "before" not in logged
    assert "after" not in logged
    assert "other thread" not in logged
    assert "too detailed" not in logged


def test_log_to_stops_when_the_block_raises(tmp_path):
    log_file = tmp_path / "run.log"
    with pytest.raises(RuntimeError), oh.log_to(str(log_file)):
        raise RuntimeError("fails")
    oh.log_error("after")

    assert "after" not in log_file.read_text()


def test_log_to_blocks_nest(tmp_path):
    outer, inner = tmp_path / "outer.log", tmp_path / "inner.log"
    with oh.log_to(str(outer)):
        oh.log_error("only outer")
        with oh.log_to(str(inner)):
            oh.log_error("both")
        oh.log_error("outer again")

    logged_outer, logged_inner = outer.read_text(), inner.read_text()
    assert all(m in logged_outer for m in ("only outer", "both", "outer again"))
    assert "both" in logged_inner
    assert "only outer" not in logged_inner
    assert "outer again" not in logged_inner


def test_log_to_in_concurrent_threads_keeps_files_separate(tmp_path):
    barrier = threading.Barrier(2)

    def work(name):
        with oh.log_to(str(tmp_path / f"{name}.log")):
            barrier.wait()  # both files are attached before either thread logs
            for i in range(20):
                oh.log_error(f"{name} {i}")
            barrier.wait()  # and both threads are done before either file closes

    threads = [threading.Thread(target=work, args=(n,)) for n in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    for name, other in (("a", "b"), ("b", "a")):
        lines = (tmp_path / f"{name}.log").read_text().splitlines()
        assert len(lines) == 20
        assert all(f" - {name} " in line for line in lines)
        assert not any(f" - {other} " in line for line in lines)


def test_configure_inside_log_to_keeps_hub_handlers(tmp_path):
    main_log = tmp_path / "main.log"
    with oh.log_to(str(tmp_path / "run.log")):
        oh.configure(log_file=str(main_log), file_log_level="INFO")
        oh.log_error("reaches main.log")

    assert "reaches main.log" in main_log.read_text()
