"""Fixture redaction (capture.minimize): the repo is public, fixtures must not
carry marketplace usernames or seller display names."""
from capture import minimize

PAGE = """<html><head><script type="application/ld+json">{"@context": "https://schema.org", "@type": "Product",
  "seller": {"name": "Jane Doe"}}</script></head><body>
  <a href="/zuriel13/">See more</a><p>zuriel13</p><p>197 sold</p>
  <a href="/about">About</a><p>about 6 hours ago</p><p>about</p>
  <p>by mariisilly</p><p>Reposhed from @razorsharpdeals</p>
  <p data-testid="ItemDetailsSellerName">Jane Doe</p>
  <a href="https://www.grailed.com/roysizzle/feedback">feedback</a>
</body></html>"""


def test_minimize_redacts_usernames_and_display_names():
    out, names = minimize(PAGE)
    assert set(names) >= {"zuriel13", "mariisilly", "razorsharpdeals", "Jane Doe"}
    for leaked in ("zuriel13", "mariisilly", "razorsharpdeals", "Jane Doe"):
        assert leaked not in out
    assert out.count("seller_redacted") >= 5


def test_minimize_leaves_site_paths_and_jsonld_keys_alone():
    out, names = minimize(PAGE)
    # "/about" is a site path even though "about" is also page text: kept by _NOT_USERNAMES,
    # so "about 6 hours ago" survives. JSON-LD "@context"/"@type" are not handles.
    assert "about 6 hours ago" in out
    assert not {"about", "context", "type"} & set(names)
    assert '"@type": "Product"' in out
