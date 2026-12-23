"""A small made-up shop website for the tests, served on 127.0.0.1. Prices and the secret word are random per
run, so a test (or a model) cannot know the answers without really reading the pages."""
import random
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

COLOURS = ["Red", "Blue", "Green", "Yellow", "Purple", "Orange"]


class Site:
    def __init__(self, port=0, seed=None):
        rng = random.Random(seed)
        self.prices = {c: f"{rng.randint(11, 98)}.{rng.randint(10, 99)}" for c in COLOURS}
        self.stock = {c: rng.randint(2, 60) for c in COLOURS}
        self.secret = "".join(rng.choice("bcdfghjklmnpqrstvwz") + rng.choice("aeiou") for _ in range(3)) + str(rng.randint(100, 999))
        self.searches = []
        self.orders = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def page(self, title, body, code=200):
                html = (f"<!doctype html><html><head><meta charset='utf-8'><title>{title}</title>"
                        "<style>body{font:16px sans-serif;margin:24px} nav a{margin-right:18px} .tall{height:2600px}"
                        " td,th{padding:6px 14px;border-bottom:1px solid #ccc}</style></head><body>"
                        "<nav><a href='/'>Home</a><a href='/products'>All widgets</a><a href='/account'>My account</a>"
                        "<a href='/about' target='_blank'>About us</a></nav>" + body + "</body></html>").encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

            def do_GET(self):
                url = urlparse(self.path)
                query = parse_qs(url.query)
                if url.path == "/":
                    return self.page("Widget Shop", """
                        <h1>Widget Shop</h1><p>Welcome to the shop. We sell widgets in six colours.</p>
                        <form action='/search'><input name='q' placeholder='Search widgets'><button type='submit'>Search</button></form>
                        <p><button id='reveal' onclick="document.getElementById('hidden').style.display='block'">Show today's code</button></p>
                        <p id='hidden' style='display:none'>Today's code is <b>%s</b>.</p>
                        <p><label>Sort by <select id='sort' onchange="document.getElementById('sorted').textContent='Sorted by: '+this.value">
                           <option>Newest</option><option>Cheapest</option><option>Most popular</option></select></label> <span id='sorted'>Sorted by: Newest</span></p>
                        <p><label><input type='checkbox' id='news' onchange="document.getElementById('newsstate').textContent=this.checked?'Subscribed':'Not subscribed'"> Send me the newsletter</label>
                           <span id='newsstate'>Not subscribed</span></p>
                        <p><button onclick="alert('Shop closes at 9pm')">Opening hours</button></p>
                        <div class='tall'><p>Scroll down for the footer.</p></div>
                        <p id='footer'>Footer: the warehouse is in Lincoln. <a href='/warehouse'>Warehouse details</a></p>""" % site.secret)
                if url.path == "/products":
                    rows = "".join(f"<tr><td><a href='/product/{c.lower()}'>{c} widget</a></td><td>{site.stock[c]} in stock</td></tr>" for c in COLOURS)
                    return self.page("All widgets", f"<h1>All widgets</h1><table><tr><th>Widget</th><th>Stock</th></tr>{rows}</table>")
                if url.path.startswith("/product/"):
                    colour = url.path.rsplit("/", 1)[1].capitalize()
                    if colour not in site.prices:
                        return self.page("Not found", "<h1>No such widget</h1>", 404)
                    return self.page(f"{colour} widget", f"""
                        <h1>{colour} widget</h1><p>Price: <b id='price'>${site.prices[colour]}</b></p><p>{site.stock[colour]} in stock.</p>
                        <form action='/order'><input type='hidden' name='item' value='{colour}'>
                        <label>How many? <input name='n' value='1'></label> <button type='submit'>Order now</button></form>""")
                if url.path == "/search":
                    q = (query.get("q") or [""])[0]
                    site.searches.append(q)
                    hits = [c for c in COLOURS if q.lower() in c.lower() or q.lower() in "widget"]
                    items = "".join(f"<li><a href='/product/{c.lower()}'>{c} widget</a></li>" for c in hits) or "<li>No widgets match.</li>"
                    return self.page("Search results", f"<h1>Results for \"{q}\"</h1><ul>{items}</ul>")
                if url.path == "/order":
                    site.orders.append(((query.get("item") or [""])[0], (query.get("n") or [""])[0]))
                    return self.page("Order placed", f"<h1>Order placed</h1><p>Thank you. Order number {len(site.orders)}.</p>")
                if url.path == "/account":
                    return self.page("My account", "<h1>My account</h1><p>You are signed in as test-user-7.</p>")
                if url.path == "/about":
                    return self.page("About us", "<h1>About us</h1><p>Founded in 1987 by two widget enthusiasts.</p>")
                if url.path == "/wrapped":
                    # How script-built sites are put together (SvelteKit, React custom elements): the whole page sits in
                    # wrappers styled display: contents, which have no box of their own while everything in them shows.
                    return self.page("Wrapped shop", """
                        <div style='display:contents'><shop-app style='display:contents'>
                          <h1>Wrapped shop</h1><p>Every widget on this page sits inside a wrapper.</p>
                          <p><a href='/warehouse'>Wrapped warehouse link</a> <button onclick="document.title='Pressed'">Wrapped button</button></p>
                          <p style='display:none'>Not shown: %s</p>
                          <p style='visibility:hidden'>Also not shown: unseen-%s</p>
                          <div style='display:contents;visibility:hidden'><p>Hidden through its wrapper: veiled-%s</p></div>
                        </shop-app></div>
                        <div style='display:none'><div style='display:contents'><p>Inside a closed box: boxed-%s</p></div></div>
                        """ % ((site.secret,) * 4))
                if url.path == "/warehouse":
                    return self.page("Warehouse", "<h1>Warehouse</h1><p>Dock 4, open weekdays.</p>")
                return self.page("Not found", "<h1>Not found</h1>", 404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
