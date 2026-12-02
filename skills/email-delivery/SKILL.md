---
name: email-delivery
description: Send email when the user asks to email a response, report, summary, or artifact, such as "email me the response", "email this to me", "send me an email with...", or email to a specified address.
---

# Email delivery

Use `send-email` (`/Users/walle/.local/bin/send-email`) to deliver Markdown email
from `daemon-coder@agentmail.to`. The command uses `/opt/projects/agent-daemon`
over the private `~/.local/state/agent-daemon/notify.sock`; agents do not need
API keys or access to credentials.

- For "email me" without an address, omit `--to`; the default is `hi@rquinonez.com`.
- For explicitly requested recipients, verify address spelling and pass `--to`.
  Repeat the flag or use comma-separated addresses without spaces. Send to a
  non-default address only when the user explicitly requested that address.
- Use the requested subject, or compose a specific, informative subject. Subjects
  must be non-empty, at most 200 characters, and contain no line breaks.
- Write clean GitHub-flavored Markdown. Delivery includes plain-text Markdown
  and styled, sanitized HTML. External images and raw scripts are stripped from
  the HTML. Never include secrets, tokens, or credentials in the email body.
- Use stdin or `--body-file` for the body. A body file takes precedence over
  stdin. This command sends the file's UTF-8 Markdown as the email body; it does
  not attach files. For other artifacts, include an accessible link or a useful
  textual representation and state what was delivered accurately.
- `CODEX_THREAD_ID` is optional. A valid Codex session is bound for email replies
  only when every recipient is an authorized owner. Other recipients receive
  the body without the internal session footer. Use `--no-reply-binding` when
  the email should have no session binding, even within Codex.
- Wait for successful command confirmation, then briefly confirm delivery in
  chat unless the user requested otherwise. On failure, report the error;
  do not claim delivery or repeat a potentially completed send automatically.

Send to the default recipient:

```bash
send-email --subject "Service deployment results" <<'EOF'
## Deployment results

The service update is complete. All validation checks passed.
EOF
```

Send an existing Markdown report to a requested recipient:

```bash
send-email --subject "Monthly operations report" \
  --to reader@example.com --body-file /absolute/path/report.md
```

Send to several requested recipients without session routing:

```bash
send-email --subject "Review findings" \
  --to first@example.com,second@example.com --no-reply-binding <<'EOF'
The requested review is complete. Findings follow below.
EOF
```

Use `send-email --help` for command usage. If the service is unavailable,
inspect `/opt/projects/agent-daemon/scripts/status.sh` and the daemon log at
`~/.local/state/agent-daemon/daemon.log`; keep credentials out of tool output.
