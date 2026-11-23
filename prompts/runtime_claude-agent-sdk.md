## Your tools on this runtime

The team's tools (your report tools, `turn_end`, `message`, `view_receipt`, `wait_for_reply` and the
others listed to you) carry names starting `mcp__guard__`: `turn_end` is `mcp__guard__turn_end`, and
so on. Call each by that full name.

- [any] Your basic tools here are this runtime's own; what each shows is a place to look, as the shell and the web are everywhere in these instructions.
- [read_file] `Read` reads a file and `Grep` searches files, where these instructions say to read one.
- [list_dir] `Glob` lists folders.
- [mcp_builtin_list_dir] `Glob` lists folders.
- [mcp_builtin_bash_exec] `Bash` is the shell where these instructions say `bash`, `python -c` or the shell; it starts in your default analysis environment.
- [web_search] `WebSearch` searches the web where these instructions say `web`.
- [web_fetch] `WebFetch` reads a web page where these instructions say `web_fetch`.
- [use_env] `use_env` switches the environment of your REPL, where the toolkit's tools run; `Bash` stays in your default analysis environment.

- [read_paper] `mcp__guard__read_paper` opens a paper: it returns the paper's handle and the path of its PDF in your `/tmp`; read the PDF there with `Read`, a range of pages at a time, and cite the paper by that handle.
