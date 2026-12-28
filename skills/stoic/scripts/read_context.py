"""Read the current Stoic account instructions, context and API reference."""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ORIGIN = "https://tryblume.ai"
READ_ONLY_POSTS = {"/api/assistant/context", "/api/rag/semantic-memory-search"}
READ_RETRY_SECONDS = 90
MAX_READ_RETRIES = 3
LOADING_PATH = "/api/agent-instructions/loading/text"
TOPICS = {
    "evidence": "behavior, health, habits, priorities, plans and retrospectives",
    "sources": "finding or interpreting personal data and checking coverage",
    "memory": "saving, correcting or forgetting shared personal context",
    "projects": "project strategy, outcomes, decisions and milestones",
    "programs": "continuing responsibilities, schedules and follow-ups",
    "writes": "note and record authorship, admin tools, timers and insights",
    "health": "health reporting, sharing and consent",
    "health-client": "implementing a health integration client",
    "execution": "implementing an external job executor",
    "events": "implementing an event listener",
}

# Identify reviewed paragraphs of the published loading_v1.md by hashing their
# heading, a newline and the verbatim paragraph. Live text is always the source.
# An edit to the paragraph or its heading makes it visible in full at startup.
PARAGRAPH_TOPICS = {
    "f43f1a7726938b2156034a54121ee9a61af316392829f6c16e5fbbab19215ef4": "start",
    "24a1541d25053be05c2a580cc8fecb6b12d462ed2979901ec25893ceeb3fb2f2": "start",
    "1d3d6bd24f1d44a487a3b5d50262ec2f367cbf0a8f55de3dbcd73dd265bba1d7": "start",
    "9b0e47885a7d3d577ebeb2b753694efe881072a26ee499f848c14d40d5ae4753": "evidence",
    "a156f152d40b51006919ee451b36b281c50d4d082ad02c5f9f19744721138c20": "evidence",
    "7dbaa710a230b1e03ebd5ee5414609c3b867db08de58ed73a9acf8005f728ba7": "sources",
    "f9e14f9af140d566c7394c00b85c48821e2fb152e8e92b8c8f0d8b6c785c35eb": "memory",
    "71e839337272ff40a7d8056b62ff6488febb703eac5fc43badb345abeb48ef67": "projects",
    "5125cd05843f97b12fb82b7c683130fbdf3fcb2416211aa72498e6c12c5400f5": "projects",
    "af683443c39fca139fab721b360e3de8544cdf9762cd6e733c80424aeb33db8d": "programs",
    "cdd956f80f593abc9ddf37e3618ba622c7e3e97ace1a6ae74fcb096c0787c865": "writes",
    "53c498c608afcc7843774d65f35947ad2d9ffca561433216c5f7e6fad75b750f": "writes",
    "6d7001227da06b6d5338fb676009ea081eb25937f7cc1d3f68cff1ec582d9ceb": "health",
    "700ca9f34509c2fbc93bd088687836514ac1c90a3589875a399200e7e9bcf605": "health-client",
    "9b2f954a9bcf40c9af77382baaecc501103108d0eef19937ea293b5b89e67cec": "execution",
    "48c86d12ea153f97c48549dc18e700c2bd9fe3003be024afc38cc494482af63b": "events",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def agent_token():
    value = os.environ.get("STOIC_API_TOKEN")
    if not value:
        path = os.environ.get("STOIC_API_TOKEN_FILE") or "~/.config/stoic/codex-token"
        try:
            value = Path(path).expanduser().read_text()
        except FileNotFoundError:
            raise ValueError("Stoic agent credential is missing.") from None
    value = value.strip()
    if not value:
        raise ValueError("Stoic agent credential is empty.")
    if not re.fullmatch(r"[!-~]+", value):
        raise ValueError("Stoic agent credential contains invalid characters.")
    return value


def read_api(path, token=None, body=None, method=None):
    request = Request(ORIGIN + path, data=body, method=method)
    if token:
        request.add_header("Authorization", "Bearer " + token)
        # Sessions share an agent credential. Send a stable opaque partition,
        # never the local thread ID or the invoking script's path.
        session = os.getenv("AGENT_COORD_SESSION_ID") or os.getenv("CODEX_THREAD_ID")
        identity = session or (sys.argv[0] if sys.argv else "")
        request.add_header(
            "X-Stoic-Agent-Session",
            hashlib.sha256(os.fsencode(identity)).hexdigest()[:32],
        )
    if body is not None:
        request.add_header("Content-Type", "application/json")
    verb = request.get_method()
    read = verb in {"GET", "HEAD"} or (verb == "POST" and path in READ_ONLY_POSTS)
    opener = build_opener(NoRedirect)
    deadline = time.monotonic() + READ_RETRY_SECONDS
    timeout = 20
    for attempt in range(MAX_READ_RETRIES + 1):
        try:
            with opener.open(request, timeout=timeout) as response:
                return response.read().decode("utf-8")
        except HTTPError as error:
            # Some integrations also return 429 from inside a handler. Never
            # infer that a mutation is safe to replay from the status alone.
            if not read or error.code != 429 or attempt == MAX_READ_RETRIES:
                raise
            value = (error.headers or {}).get("Retry-After", "").strip()
            delay = 2**attempt
            if value.isascii() and value.isdigit():
                if len(value) > 9:
                    raise
                delay = max(1, int(value))
            if time.monotonic() + delay >= deadline:
                raise
            time.sleep(delay)
            timeout = min(20, deadline - time.monotonic())
            if timeout <= 0:
                raise
            error.close()


def select_instructions(document, requested):
    """Show owner additions and edits on startup and on subsequent topic reads."""
    visible = []
    available = set()
    parts = re.split(r"^(#{1,6} [^\n]+)$", document, flags=re.MULTILINE)
    active = requested or {"start"}
    for heading, body in zip(["", *parts[1::2]], parts[::2]):
        selected = []
        for block in re.split(r"\n[ \t]*\n", body.strip("\n")):
            if not block:
                continue
            digest = hashlib.sha256((heading + "\n" + block).encode()).hexdigest()
            topic = PARAGRAPH_TOPICS.get(digest)
            if topic in TOPICS:
                available.add(topic)
            if topic is None or topic in active:
                selected.append(block)
        if selected or not body.strip():
            visible.extend(part for part in [heading, *selected] if part)
    if requested - available:
        visible.append(
            "No separate instructions for "
            + ", ".join(sorted(requested - available))
            + "."
        )
    if not requested and available:
        descriptions = [
            f"  {name} — {description}"
            for name, description in TOPICS.items()
            if name in available
        ]
        visible.append(
            "Read applicable instructions with topic NAME [NAME ...]\n"
            + "\n".join(descriptions)
        )
    return "\n\n".join(visible)


def display_context(bundle):
    # The app embeds named JSON sections inside a string. Decode the envelope
    # before displaying it. Unknown formats and fields pass through intact.
    # Stoic directives are retired; prompts live in Stoic notes instead.
    bundle = {key: value for key, value in bundle.items() if key != "llm_directives"}
    context = bundle.get("context")
    if isinstance(context, str):
        match = re.fullmatch(
            r"<context_sections>\s*(.*?)\s*</context_sections>", context, re.DOTALL
        )
        if match:
            try:
                sections = json.loads(match[1])
            except ValueError:
                sections = None
            if isinstance(sections, dict):
                retrieval = sections.get("rag_retrieval")
                if isinstance(retrieval, str) and retrieval:
                    try:
                        sections["rag_retrieval"] = json.loads(retrieval)
                    except ValueError:
                        pass
                memory = bundle.get("long_term_memory")
                content = memory.get("content") if isinstance(memory, dict) else None
                rendered = sections.get("long_term_memory")
                if (
                    isinstance(content, str)
                    and content
                    and isinstance(rendered, str)
                    and content in rendered
                ):
                    sections["long_term_memory"] = rendered.replace(
                        content, "[see long_term_memory.content]", 1
                    )
                bundle = {**bundle, "context": sections}
    return json.dumps(bundle, ensure_ascii=False, indent=2)


def guide_section(guide, query):
    headings = list(re.finditer(r"^## ([^\n]+)$", guide, re.MULTILINE))
    titles = [heading[1] for heading in headings]
    if not titles:
        raise ValueError("Guide headings unavailable. Read /llms.txt directly.")
    if not query:
        return "\n".join(titles)
    exact = [
        index
        for index, title in enumerate(titles)
        if query.casefold() == title.casefold()
    ]
    matches = exact or [
        index
        for index, title in enumerate(titles)
        if query.casefold() in title.casefold()
    ]
    if not matches:
        # Match ordinary plural forms and nonadjacent heading terms first.
        def words(text):
            return {word.rstrip("s") for word in re.findall(r"\w+", text.casefold())}

        terms = words(query)
        matches = [
            index
            for index, title in enumerate(titles)
            if terms and terms <= words(title)
        ]
    if not matches:
        matches = [
            index
            for index, heading in enumerate(headings)
            if terms
            and terms
            <= words(
                guide[
                    heading.end() : headings[index + 1].start()
                    if index + 1 < len(headings)
                    else len(guide)
                ]
            )
        ]
    if len(matches) != 1:
        raise ValueError(
            "Choose one API section:\n"
            + "\n".join(titles[i] for i in matches or range(len(titles)))
        )
    index = matches[0]
    end = headings[index + 1].start() if index + 1 < len(headings) else len(guide)
    return guide[headings[index].start() : end].strip()


def search_arguments(command, *, optional_query=False):
    command.add_argument("query", nargs="?" if optional_query else None)
    command.add_argument(
        "--from", dest="start_date", type=iso_date, metavar="YYYY-MM-DD"
    )
    command.add_argument("--to", dest="end_date", type=iso_date, metavar="YYYY-MM-DD")
    command.add_argument("--detail", choices=("summary", "full_narrative"))


def iso_date(value):
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError()
    except ValueError:
        raise argparse.ArgumentTypeError("Use a valid YYYY-MM-DD date.") from None
    return value


def retrieval_body(args):
    query = (args.query or "").strip()
    if args.command == "search" and not query:
        raise ValueError("Search query must not be empty.")
    if args.start_date and args.end_date and args.start_date > args.end_date:
        raise ValueError("--from must not be after --to.")
    body = {"query": query} if query else {}
    if not query and (args.start_date or args.end_date or args.detail):
        raise ValueError("Search options require a query.")
    for name, value in (
        ("start_date", args.start_date),
        ("end_date", args.end_date),
        ("detail_level", args.detail),
    ):
        if value:
            if args.command == "search":
                name = {
                    "start_date": "time_range_start",
                    "end_date": "time_range_end",
                }.get(name, name)
            body[name] = value
    return json.dumps(body).encode("utf-8")


def request_body(args):
    value = sys.stdin.read() if args.data_stdin else args.json_body
    if value is None:
        return None
    try:

        def invalid_constant(value):
            raise ValueError("Non-finite numbers are not valid JSON.")

        json.loads(value, parse_constant=invalid_constant)
    except ValueError as exc:
        raise ValueError(f"Invalid JSON body: {exc}") from None
    return value.encode("utf-8")


class AuthenticatedAPI:
    def __init__(self, token):
        self.token = token
        self.verified = False

    def request(self, method, path, body=None):
        parsed = urlsplit(path)
        if (
            not path.startswith("/api/")
            or parsed.scheme
            or parsed.netloc
            or parsed.fragment
            or any(character.isspace() for character in path)
            or "\\" in path
        ):
            raise ValueError(
                "Use an absolute /api/... path on Stoic, with an optional query string."
            )
        if method in {"POST", "PUT", "PATCH", "DELETE"} and not self.verified:
            identity = json.loads(read_api("/api/auth/web/me", self.token))
            if not isinstance(identity, dict) or identity.get("actor") != "agent":
                raise ValueError(
                    "Refusing mutation: /api/auth/web/me must return actor: agent."
                )
            self.verified = True
        return read_api(path, self.token, body, method=method)


def display_response(response):
    if not response:
        return ""
    try:
        return json.dumps(json.loads(response), ensure_ascii=False, indent=2)
    except ValueError:
        return response


def http_error(error):
    hint = {
        401: " Check the credential and sign in again if expired.",
        403: " Check account permissions.",
    }
    with error:
        body = error.read().decode("utf-8", errors="replace")
    detail = "\n" + display_response(body) if body else ""
    return f"Stoic returned HTTP {error.code}.{hint.get(error.code, '')}{detail}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    search_arguments(
        commands.add_parser(
            "start", help="read instructions, personal context and optional KES results"
        ),
        optional_query=True,
    )
    search_arguments(
        commands.add_parser("search", help="search KES with source provenance")
    )
    commands.add_parser("topic", help="read instructions for a task").add_argument(
        "topics", nargs="+", choices=TOPICS
    )
    commands.add_parser("api", help="list or read API guide sections").add_argument(
        "section", nargs="?"
    )
    for method in ("get", "post", "put", "patch", "delete"):
        command = commands.add_parser(
            method, help=f"authenticated HTTP {method.upper()} on /api/..."
        )
        command.add_argument("path")
        body = command.add_mutually_exclusive_group()
        body.add_argument("--json", dest="json_body", metavar="BODY")
        body.add_argument("--data-stdin", action="store_true")
    args = parser.parse_args()
    if args.command == "api":
        print(guide_section(read_api("/llms.txt"), args.section))
        return
    if args.command in {"get", "post", "put", "patch", "delete"}:
        body = request_body(args)
        response = AuthenticatedAPI(agent_token()).request(
            args.command.upper(), args.path, body
        )
        if response:
            print(display_response(response))
        return
    if args.command in {"start", "search"}:
        body = retrieval_body(args)
    token = agent_token()
    if args.command == "search":
        print(
            display_response(read_api("/api/rag/semantic-memory-search", token, body))
        )
        return
    instructions = read_api(LOADING_PATH, token)
    if args.command == "topic":
        print(select_instructions(instructions, set(args.topics)))
        return
    bundle = json.loads(read_api("/api/assistant/context", token, body))
    print(select_instructions(instructions, set()))
    print("\nPersonal context\n" + display_context(bundle))


if __name__ == "__main__":
    try:
        main()
    except HTTPError as error:
        sys.exit(http_error(error))
    except (OSError, URLError, ValueError) as error:
        sys.exit(f"Stoic request failed: {error}")
