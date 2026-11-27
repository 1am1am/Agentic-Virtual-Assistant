# Vendored front-end files (owner M1)

`htmx.min.js` and `pico.min.css` are committed here (no JS build step, docs/01 §6; no network needed on the demo laptop).
`base.html` loads them as `/static/vendor/htmx.min.js` and `/static/vendor/pico.min.css`; never link a CDN.

| File | Version | Source |
|---|---|---|
| htmx.min.js | 2.0.11 | npm package `htmx.org@2.0.11` (`dist/htmx.min.js`); 2.0.x is the npm `latest` line, 4.x is still the `next` tag and is not used |
| pico.min.css | 2.1.1 | npm package `@picocss/pico@2.1.1` (`css/pico.min.css`), MIT licence |

The SHA-256 of each file, so a changed file is noticed in review. `tests/unit/core/test_vendor_assets.py` compares them
(line endings are normalised first, so a Windows checkout with `core.autocrlf` still passes).

| File | SHA-256 |
|---|---|
| htmx.min.js | d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717 |
| pico.min.css | fbc9a63fc9fc9f72d12fd7fc9806e11fa9f77ae4f9cad146b27003a1119ba3db |

Check on your machine (the values above must match):

```bash
sha256sum app/web/static/vendor/htmx.min.js app/web/static/vendor/pico.min.css
# PowerShell: Get-FileHash -Algorithm SHA256 app/web/static/vendor/htmx.min.js, app/web/static/vendor/pico.min.css
```

Re-download (only when changing a version):

```bash
npm pack htmx.org@2.0.11 @picocss/pico@2.1.1   # then copy package/dist/htmx.min.js and package/css/pico.min.css
```

Changing a version: update both tables above, run the manual 360 px check and the render tests, and mention it in the PR.
