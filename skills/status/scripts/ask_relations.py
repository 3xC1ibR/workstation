"""Join Ribbon Field asks to retained Status series without persisting either side of the join."""
from collections import defaultdict
import re
from urllib.parse import urlsplit

from ribbon_field_asks import shared_threads, shared_workspaces

# Consume the whole address, including an external hostname, before considering a local path.
ADDRESS = re.compile(r"""(?:https?://|(?<![\w/])/)[^\s<>"'()\[\]]+""")
ITEM_ROUTE = re.compile(r"/(?:reports|operations|deliveries)/[a-f0-9]{64}$")


def item_route(address, addresses):
    try:
        target = urlsplit(address)
        path = addresses.internal(target._replace(query="", fragment="").geturl())
    except ValueError:
        return None
    if path:
        route = path.removeprefix(addresses.base)
        if ITEM_ROUTE.fullmatch(route):
            return route
    return None


def link_asks(asks, operations, deliveries, addresses):
    """Index every retained version; return explicit references first, then dedicated threads or exclusive workspace."""
    all_items = [*operations, *deliveries]
    aliases, titles, workspaces = {}, {}, {}
    threads = defaultdict(list)
    explicit_by_ask = defaultdict(list)
    shared = shared_workspaces(operations)
    shared_conversations = shared_threads(operations)
    for item in all_items:
        is_delivery = "series" in item
        if is_delivery:
            route = "/deliveries/" + item["series"]
            versions_path = "/deliveries/"
        else:
            route = "/operations/" + item["id"]
            versions_path = "/reports/"
            workspace = item["origin"].get("workspace")
            if workspace and workspace not in shared:
                workspaces[workspace] = route
        titles[route] = item["title"]
        aliases[route] = route
        for ask_number in item.get("explicit_asks") or ():
            cleaned = str(ask_number).strip().lstrip("#")
            if cleaned:
                explicit_by_ask[cleaned].append(route)
        for version in item["versions"]:
            aliases[versions_path + version["id"]] = route
        for thread in item["threads"]:
            if is_delivery or thread not in shared_conversations:
                threads[thread].append(route)

    result = []
    for ask in asks:
        references = {}
        for field in ("link", "context"):
            for token in ADDRESS.findall(ask.get(field) or ""):
                address = token.rstrip(".,;:!?")
                route = item_route(address, addresses)
                if route:
                    references[address] = aliases.get(route)
        routes = dict.fromkeys(route for route in references.values() if route)
        if ask.get("id") is not None:
            routes.update(dict.fromkeys(explicit_by_ask.get(str(ask["id"]).strip().lstrip("#"), ())))
        for thread in (ask.get("session_id"), ask.get("thread_id")):
            routes.update(dict.fromkeys(threads.get(thread, ())))
        if not routes and not references and ask.get("cwd") in workspaces:
            routes[workspaces[ask["cwd"]]] = None
        result.append({**ask, "references": references,
                       "related_items": [{"path": route, "title": titles[route]} for route in routes]})
    return result


def asks_by_item(asks):
    related = defaultdict(list)
    for ask in asks:
        for item in ask["related_items"]:
            related[item["path"]].append(ask)
    return related
