## Your tools on this runtime

The team's tools (your report tools, `turn_end`, `message`, `view_receipt`, `wait_for_reply`, the
toolkit's tools, the papers and literature tools) are served by the `guard` tool server under the
names these instructions use: call `turn_end` as `turn_end`, and so on. Ask a person through
`message` with `to="human"`.

- [any] Your basic tools here are this runtime's own; what each shows is a place to look, as the shell and the web are everywhere in these instructions.
- [mcp_builtin_bash_exec] `exec_command` runs a shell command and returns its output: use it where these instructions say `bash`, `python -c` or the shell; it starts in your default analysis environment. A command still running when its wait ends goes on in the background under a session id; `write_stdin` sends that session input (or nothing) and returns its new output, so read each command's output to its end before you rely on it.
- [read_file] `exec_command` reads and lists files where these instructions say to read one.
- [list_dir] `exec_command` lists folders.
- [mcp_builtin_list_dir] `exec_command` lists folders.
- [web_search] The web search tool searches the web where these instructions say `web`.
- [web_fetch] The web search tool is where these instructions say `web_fetch`.
- [use_env] `use_env` switches the environment of your REPL, where the toolkit's tools run; `exec_command` stays in your default analysis environment.
