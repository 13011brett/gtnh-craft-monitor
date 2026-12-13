"""The single-page frontend (with per-path OpenGraph tags for link
unfurling) and icon images."""

import hashlib
import math
import os
import re
from html import escape as html_escape
from urllib.parse import quote, unquote

from flask import abort, Blueprint, request, Response, send_from_directory

from gcm import app_icons, auth, charts, config, embeds, icons, inventory, job_links, mctext, recipe_card, security, state, store


bp = Blueprint("pages", __name__)


@bp.before_app_request
def recolored_icon():
    """With ICON_COLOR set, static/icons/ in that colour (gcm/app_icons.py)
    instead of the files as they are; the favicon with ?dot=, with a dot
    on it (static/js/page-title.js)."""
    if not request.path.startswith("/static/icons/"):
        return None
    name = request.path.rsplit("/", 1)[1]
    dot = request.args.get("dot")
    made = app_icons.badged(name, config.ICON_COLOR, dot) if dot else None
    if made is None and config.ICON_COLOR is not None:
        made = app_icons.recolored(name, config.ICON_COLOR)
    if made is None:
        return None
    data, mimetype = made
    return Response(data, mimetype=mimetype)


@bp.route("/favicon.ico")
@auth.public
def favicon():
    """For clients that look for a site's icon at /favicon.ico rather than
    in the page's <link rel="icon"> (an MCP connector's, for one): the
    32px favicon, recoloured as the rest of static/icons/ is, and
    revalidated as they are, so a new logo or colour shows."""
    if config.ICON_COLOR is not None:
        data, mimetype = app_icons.recolored("favicon-32.png", config.ICON_COLOR)
        res = Response(data, mimetype=mimetype)
    else:
        res = send_from_directory(os.path.join(STATIC_DIR, "icons"), "favicon-32.png", mimetype="image/png")
    res.headers["Cache-Control"] = "no-cache"
    return res


@bp.route("/icons")
@auth.public
def icon():
    # Deliberately a query param, not /icons/<path:...> - an encoded
    # slash (%2F) inside a URL *path segment* gets mangled or rejected by
    # a lot of reverse proxies (security measure against path-traversal
    # tricks), even though the icon paths from NESQL are inherently
    # slash-containing (item/gregtech/whatever.png). Query string values
    # don't have that problem - %2F there just decodes normally.
    #
    # ?key=modid:internalname:damage instead of a path is for the page's
    # fixed icons (the favicon, the Blank Pattern badge): an item, whose
    # image is .webp in one bundle and .png in another.
    key = request.args.get("key", "")
    img_path = icons.icon_for_key(key) if key else request.args.get("path", "")
    if not img_path:
        abort(404)
    # Animated icons are animated WebPs (APNGs in older bundles); ?still=1
    # asks for just the first frame. ?notification=1 is that as a PNG,
    # scaled up for a notification.
    if request.args.get("notification") == "1":
        data = icons.read_notification_image(img_path)
    elif request.args.get("still") == "1":
        data = icons.read_still_image(img_path)
    else:
        data = icons.read_image(img_path)
    if data is None:
        abort(404)
    return Response(
        data,
        mimetype=icons.image_mimetype(data),
        headers={
            # A path's image never changes (its version prefix does), safe
            # to cache hard; a key's changes with the bundle.
            "Cache-Control": "public, max-age=86400" if key else "public, max-age=604800, immutable",
        },
    )


NETWORK_ITEM_PATH_PREFIX = "/network/item/"


def parse_item_url_path(identifier):
    """Mirrors the frontend's own parseItemUrlPath() exactly: mod:internal
    or mod:internal:damage for an item, bare internal for a fluid (kind
    inferred from whether a colon is present at all - a fluid's internal
    name never contains one, an item's mod:internal always does - same
    heuristic already trusted elsewhere in this codebase for exactly this
    distinction, see the Cryotheum fix). An NBT variant's id follows a
    "~" (mod:internal:damage~variant). Essentia is "@" and its aspect
    tag (@ordo): neither a fluid name nor an item id has an "@"."""
    identifier, _, variant = identifier.partition("~")
    parts = [unquote(p) for p in identifier.split(":")]
    if len(parts) == 1 and parts[0].startswith("@"):
        return {"mod": None, "internal": parts[0][1:], "damage": None, "kind": "essentia", "variant": None}
    if len(parts) == 1:
        return {"mod": None, "internal": parts[0], "damage": None, "kind": "fluid", "variant": None}
    mod = parts[0] or None
    internal = parts[1]
    damage = int(parts[2]) if len(parts) >= 3 and parts[2] else 0
    return {
        "mod": mod,
        "internal": internal,
        "damage": damage,
        "kind": "item",
        # Only ever hex with an optional "L" prefix (gcm/inventory.py).
        "variant": variant if re.fullmatch(r"[0-9A-Za-z]{1,16}", variant) else None,
    }


def _job_preview(named, icon_url, page_url):
    """(title, description, component embed) for a link to one job
    (gcm/job_links.py), as it is now. Discord keeps a preview, so the
    embed's times are Discord timestamps, which it keeps current."""
    cpu, t = named
    found = job_links.lookup(cpu, t)
    on_cpu = f"CPU {mctext.plain(cpu)}"
    md_cpu = f"CPU {embeds.md_escape(cpu)}"
    if found["state"] == "live":
        job = found["job"]
        title = mctext.plain(job.get("final_output") or "") or "Craft"
        parts = []
        if job.get("progress_percent") is not None:
            parts.append(f"{job['progress_percent']}%")
        desc = " · ".join([f"Crafting on {on_cpu}", *parts])
        md = " · ".join([f"Crafting on {md_cpu}", *parts])
        eta = job.get("eta_seconds")
        if eta is not None:
            desc += f" · ~{job_links.duration(eta)} left"
            if job.get("reported_at"):
                # A countdown Discord keeps going: "due in 25 minutes",
                # and "due 5 minutes ago" once the estimate has passed.
                md += f" · due <t:{math.floor(job['reported_at'] + eta)}:R>"
            else:
                md += f" · ~{job_links.duration(eta)} left"
        if job.get("started_known"):
            md += f"\n-# Started <t:{math.floor(job['started_at'])}:R>"
        icon = job.get("final_output_icon")
    elif found["state"] == "ended":
        event = found["event"]
        title = mctext.plain(event.get("itemName") or "") or "Craft"
        if event["status"] == "incomplete":
            progress = f" at {event['progress']}%" if event.get("progress") is not None else ""
            verb, md_verb = f"Stopped{progress} on {on_cpu}", f"Stopped{progress} on {md_cpu}"
        else:
            verb, md_verb = f"Finished on {on_cpu}", f"Finished on {md_cpu}"
        took = ""
        if event.get("startedAt") is not None:
            took = f", took {job_links.duration(event['finishedAt'] - event['startedAt'])}"
        desc = verb + took
        md = f"{md_verb} <t:{math.floor(event['finishedAt'])}:R>{took}"
        icon = event.get("icon")
    elif found["state"] == "ending":
        title, desc, icon = "Craft", f"Just ended on {on_cpu}", None
        md = f"Just ended on {md_cpu}"
    else:
        title, desc, icon = "Craft", f"This craft on {on_cpu} has ended", None
        md = f"This craft on {md_cpu} has ended"
    return title, desc, embeds.job(title, md, icon_url(icon), page_url)


def _recipe_preview(args, icon_url, base, page_url):
    """(title, description, card image URL, its size, component embed) for
    a link to a page of the recipe book."""
    try:
        page = recipe_card.Page(args)
    except ValueError:  # an unknown item, or no recipes in the game data
        return "Recipes", "GTNH recipe book", None, None, None
    row = page.row
    if row is None:
        return page.item, f"{page.heading()} · No recipes", None, None, None
    title = mctext.plain(next((e.get("name") for e in row.get("outputs", []) if e.get("name")), "")) or page.item
    words = recipe_card.summary(row)
    desc = f"{page.position()}\n{words}" if words else page.position()
    query = {"key": args.get("key"), "dir": page.direction, "map": page.map, "page": page.index + 1,
             "v": page.version_tag}
    image = f"{base}/api/recipes/card.png?" + "&".join(f"{k}={quote(str(v), safe='')}" for k, v in query.items())
    md = f"{embeds.md_escape(page.position())}\n{embeds.md_escape(words)}" if words else embeds.md_escape(page.position())
    if page.direction == "using" or title != page.item:
        md = f"-# {embeds.md_escape(page.heading())}\n{md}"
    output = recipe_card.display_first(row.get("outputs"))
    embed = embeds.recipe(title, md, icon_url(output.get("icon")) if output else None, image, page_url)
    return title, desc, image, recipe_card.size(page), embed


def _build_og_tags(path, args):
    base = request.url_root.rstrip("/")
    # request.full_path always appends a trailing "?" even with no query
    # string at all (a known Flask quirk) - only include it when there's
    # an actual query to preserve, or a plain /crafts link would render
    # as ".../crafts?" for no reason.
    full_path = path + (
        "?" + request.query_string.decode("utf-8") if request.query_string else ""
    )
    title = "GTNH Monitor"
    desc = "GTNH crafting, power, and network monitor"
    image = None
    image_size = (charts.WIDTH_PX, charts.HEIGHT_PX)
    # A Discord component embed (gcm/embeds.py), for the pages it suits.
    embed = None
    page_url = base + full_path

    def icon_url(path):
        url = icons.notification_icon_url(path)
        return base + url if url else None

    if auth.is_private():
        # Link previews are fetched signed out, by anyone the link reaches.
        pass
    elif path in ("/", "/crafts") and job_links.parse(args):
        title, desc, embed = _job_preview(job_links.parse(args), icon_url, page_url)

    elif path in ("/", "/crafts"):
        with state.crafts_lock:
            jobs = state.crafts.get("jobs", [])
        total = len(jobs)
        busy = sum(1 for j in jobs if j.get("busy"))
        title = "Crafts"
        desc = (
            f"{busy} of {total} crafting CPUs busy" if total else "No crafting data yet"
        )
        embed = embeds.crafts(jobs, desc, lambda j: icon_url(j.get("final_output_icon")), page_url)

    elif path == "/power":
        # The latest raw reading, like the page's own readout - not the
        # last bucket of a downsampled range.
        machine, _ = store.power.pick(args.get("machine"))
        latest = store.power.latest(machine)
        title = f"Power · {machine}" if machine else "Power"
        if latest:
            stored, capacity, threshold = latest[1], latest[2], latest[5]
            if threshold:  # an LSC in wireless mode: its 5-minute buffer
                pct = round(stored / threshold * 100, 1)
                desc = (
                    f"{charts.format_qty(stored)} EU stored, {pct}% of its "
                    f"{charts.format_qty(threshold)} EU wireless threshold"
                )
            elif capacity:
                pct = round(stored / capacity * 100, 1)
                desc = f"{charts.format_qty(stored)} EU stored of {charts.format_qty(capacity)} EU ({pct}%)"
            else:  # no capacity: the wireless network
                desc = f"{charts.format_qty(stored)} EU stored"
            _, rows = store.power.range_readings("day", machine)
            image = (
                f"{base}/api/power/chart.png?range=day&machine={quote(machine, safe='')}"
                f"&v={charts.version(rows)}"
            )
        else:
            desc = "No power data yet"
        embed = embeds.power(title, desc, image, page_url)

    elif path.startswith(NETWORK_ITEM_PATH_PREFIX):
        identifier = path[len(NETWORK_ITEM_PATH_PREFIX) :]
        parsed = parse_item_url_path(identifier) if identifier else {}
        mod = parsed.get("mod")
        internal = parsed.get("internal")
        damage = parsed.get("damage")
        kind = parsed.get("kind") or "item"
        variant = parsed.get("variant")
        if internal:
            label, size, icon = inventory.item_display_info(mod, internal, damage, kind, variant)
            title = mctext.plain(label) if label else "Item"
            unit = " mB" if kind == "fluid" else ""
            desc = (
                f"Currently stored: {size:,.0f}{unit}"
                if size is not None
                else "No data yet"
            )
            q = f"mod={mod or ''}&internal={internal}&damage={damage if damage is not None else ''}&kind={kind}"
            if variant:
                q += f"&variant={variant}"
            v = inventory.day_chart_version(mod, internal, damage, kind, variant)
            image = f"{base}/api/network/history/chart.png?{q}&range=day&v={v}"
            embed = embeds.item(title, desc, icon_url(icon), image, page_url)
        else:
            title = "Item"

    elif path == "/recipes" and args.get("key"):
        title, desc, image, image_size, embed = _recipe_preview(args, icon_url, base, page_url)

    elif path == "/network":
        with state.network_lock:
            items = state.network["items"]
        item_count = sum(1 for it in items if (it.get("kind") or "item") == "item")
        fluid_count = sum(1 for it in items if it.get("kind") == "fluid")
        essentia_count = sum(1 for it in items if it.get("kind") == "essentia")
        title = "Network"
        desc = (
            f"{item_count} items, {fluid_count} fluids"
            + (f", {essentia_count} essentia" if essentia_count else "")
            + " tracked"
            if items
            else "No network scan yet"
        )

    tags = (
        f'<meta property="og:site_name" content="GTNH Monitor">\n'
        f'<meta property="og:title" content="{html_escape(title)}">\n'
        f'<meta property="og:description" content="{html_escape(desc)}">\n'
        f'<meta property="og:type" content="website">\n'
        f'<meta property="og:url" content="{html_escape(page_url)}">\n'
        # Tints the mobile browser chrome (address bar) to match the
        # page instead of showing a default color - two variants, one
        # per scheme, matching the same light/dark split the site's own
        # CSS already does (:root vs the prefers-color-scheme override).
        # Dark goes last: Discord ignores media and takes the last one as
        # a preview's accent, where the light one is near-white.
        f'<meta name="theme-color" content="#f4f5f7" media="(prefers-color-scheme: light)">\n'
        f'<meta name="theme-color" content="#0f1115" media="(prefers-color-scheme: dark)">\n'
    )
    if image:
        # Discord picks between a large (~400px, below the text) and a
        # small thumbnail (~80x80px, beside the text) embed layout based
        # on two signals - twitter:card is the more reliable one on its
        # own (confirmed even Discord's own developer portal uses this
        # exact tag for its own link previews, so this isn't a trick,
        # it's the documented mechanism), and explicit width/height are
        # a secondary signal that also lets Discord skip fetching the
        # image first just to check its aspect ratio. Without either,
        # it was evidently landing on the thumbnail layout by default.
        tags += (
            f'<meta property="og:image" content="{html_escape(image)}">\n'
            f'<meta property="og:image:width" content="{image_size[0]}">\n'
            f'<meta property="og:image:height" content="{image_size[1]}">\n'
            f'<meta name="twitter:card" content="summary_large_image">\n'
        )
    return tags + embeds.script_tag(embed)


@bp.route("/", methods=["GET"])
@bp.route("/crafts", methods=["GET"])
@bp.route("/power", methods=["GET"])
@bp.route("/meteors", methods=["GET"])
@bp.route("/network", methods=["GET"])
@bp.route("/recipes", methods=["GET"])
@bp.route("/network/item/<identifier>", methods=["GET"])
@auth.public
def index(identifier=None):
    html = INDEX_HTML.replace(
        "<!--OG_TAGS-->", _build_og_tags(request.path, request.args)
    )
    response = Response(html, mimetype="text/html")
    response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    return response


@bp.route("/sw.js", methods=["GET"])
@auth.public
def service_worker():
    # From the site root rather than /static/, so its scope covers the
    # whole page - iOS only delivers pushes to a worker that does.
    response = send_from_directory(STATIC_DIR, "sw.js", mimetype="text/javascript")
    # Browsers check for a new worker on each load; never let a cache
    # keep an old one running.
    response.headers["Cache-Control"] = "no-cache"
    return response


@bp.route("/static/js/<name>", methods=["GET"])
@auth.public
def js_module(name):
    source = JS_MODULES.get(name)
    if source is None:
        abort(404)
    response = Response(source, mimetype="text/javascript")
    response.headers["Cache-Control"] = "no-cache"
    response.add_etag()
    return response.make_conditional(request)


INDEX_HTML_PATH = os.path.join(config.SERVER_DIR, "index.html")
STATIC_DIR = os.path.join(config.SERVER_DIR, "static")
JS_DIR = os.path.join(STATIC_DIR, "js")
INDEX_HTML = None
CONTENT_SECURITY_POLICY = None
# static/js/*.js by file name, with every import stamped like main.js.
JS_MODULES = {}

# Only the one form the modules use: `... from './name.js';`.
_MODULE_IMPORT = re.compile(r"(\bfrom\s+'\./[\w-]+\.js)'")


def _asset_version():
    """Short hash of everything under static/, appended to asset URLs as
    ?v=... so a deploy with changed CSS/JS is never served from a stale
    browser cache."""
    digest = hashlib.sha256()
    for dirpath, dirnames, filenames in sorted(os.walk(STATIC_DIR)):
        dirnames.sort()
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            digest.update(os.path.relpath(path, STATIC_DIR).encode("utf-8"))
            with open(path, "rb") as f:
                digest.update(f.read())
    return digest.hexdigest()[:12]


def load_index_html():
    global INDEX_HTML, CONTENT_SECURITY_POLICY
    version = _asset_version()
    with open(INDEX_HTML_PATH, "r", encoding="utf-8") as f:
        INDEX_HTML = f.read().replace("__ASSET_VERSION__", version)
    # Modules import each other with the same ?v= as main.js. Without
    # it a browser can pair a new main.js with an old module it still
    # has cached - a missing export then stops the whole page from
    # running (seen on Android Chrome despite no-cache). With it, each
    # release's modules are all new URLs.
    JS_MODULES.clear()
    for name in os.listdir(JS_DIR):
        if name.endswith(".js"):
            with open(os.path.join(JS_DIR, name), encoding="utf-8") as f:
                JS_MODULES[name] = _MODULE_IMPORT.sub(rf"\1?v={version}'", f.read())
    # Derived from the page itself so the policy can't drift from it.
    CONTENT_SECURITY_POLICY = security.content_security_policy(
        external_scripts=re.findall(r'<script\b[^>]*\bsrc="(https://[^"]+)"', INDEX_HTML),
        inline_style_values=re.findall(r'\sstyle="([^"]*)"', INDEX_HTML),
    )
