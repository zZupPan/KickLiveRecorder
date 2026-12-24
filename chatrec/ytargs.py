"""Keep the "extra yt-dlp arguments" setting from running commands or touching files.

Upstream compares the text with a list of options, which misses some (--netrc-cmd runs a
shell command) and every shortened or joined spelling (--netrc-c, -oNAME). Here yt-dlp's
own parser says which option is meant. Refused options are left out and logged; the
recording runs with the rest, so a channel never stops being recorded because of this.
"""
from __future__ import annotations

import logging
from optparse import BadOptionError

log = logging.getLogger("chatrec")

BLOCKED = {
    # run commands or load code
    "--exec", "--exec-before-download", "--netrc-cmd", "--use-postprocessor", "--plugin-dirs", "--alias",
    "--downloader", "--downloader-args", "--postprocessor-args", "--ffmpeg-location", "--update", "--update-to",
    # read or write files of the caller's choice
    "--config-locations", "--batch-file", "--load-info-json", "--enable-file-urls", "--output", "--paths",
    "--print-to-file", "--cookies", "--cookies-from-browser",
    # have a setting of their own, or hide the log the recorder reads
    "--proxy", "--print", "--output-na-placeholder",
}


def _split(parser, parts: list[str]) -> list[tuple[list[str], set[str]]]:
    """Group the arguments as yt-dlp would: [(tokens, names of the options in them)].
    Text that belongs to no option gets the name "" (yt-dlp would download it as a URL)."""
    out, i = [], 0
    while i < len(parts):
        arg, used, names = parts[i], 1, set()
        if arg.startswith("--") and arg != "--":
            name, joined, _ = arg.partition("=")
            try:
                opt = parser._long_opt[parser._match_long_opt(name)]
            except BadOptionError:
                out.append(([arg], {name}))   # yt-dlp stops with a clear message
                i += 1
                continue
            names.update(opt._long_opts)
            if opt.takes_value():
                used += opt.nargs - bool(joined)
        elif arg.startswith("-") and arg not in ("-", "--"):
            for pos, char in enumerate(arg[1:], 2):
                opt = parser._short_opt.get("-" + char)
                if opt is None:
                    break
                names.update(opt._long_opts or opt._short_opts)
                if opt.takes_value():
                    used += opt.nargs - bool(arg[pos:])
                    break
        else:
            names.add("")
        out.append((parts[i:i + used], names))
        i += used
    return out


def safe(parts: list[str]) -> list[str]:
    """The arguments without the refused ones."""
    try:
        from yt_dlp.options import create_parser

        keep = []
        for tokens, names in _split(create_parser(), parts):
            if names & BLOCKED or "" in names:
                log.warning("extra yt-dlp arguments: ignored %s, not allowed for security reasons",
                            next(iter(names & BLOCKED), "text without an option"))
            else:
                keep += tokens
        return keep
    except Exception as exc:
        log.warning("extra yt-dlp arguments: all ignored, they could not be checked: %s", exc)
        return []
