"""Join Ribbon Field asks to retained Status series without persisting either side of the join."""
from collections import defaultdict
import re
from urllib.parse import urlsplit

from ribbon_field_asks import shared_workspaces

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
    """Index every retained version; return explicit references first, then related threads or workspace."""
    aliases, titles, workspaces = {}, {}, {}
    threads = defaultdict(list)
    shared = shared_workspaces(operations)
    for item in [*operations, *deliveries]:
        if "series" in item:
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
        for version in item["versions"]:
            aliases[versions_path + version["id"]] = route
        for thread in item["threads"]:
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
