# Vendored front-end files (owner M1)

Put the pinned `htmx.min.js` and `pico.min.css` here (no JS build step, docs/01 §6). Record the exact versions below.
`base.html` loads them as `/static/vendor/htmx.min.js` and `/static/vendor/pico.min.css`; never link a CDN.

| File | Version | Source |
|---|---|---|
| htmx.min.js | 2.0.11 | npm package `htmx.org@2.0.11` (`dist/htmx.min.js`); 2.0.x is the npm `latest` line, 4.x is still the `next` tag and is not used |
| pico.min.css | 2.1.1 | npm package `@picocss/pico@2.1.1` (`css/pico.min.css`) |

After downloading, write the SHA-256 of each file here (`sha256sum app/web/static/vendor/*`), so a changed file is noticed in review:

| File | SHA-256 |
|---|---|
| htmx.min.js | TBD |
| pico.min.css | TBD |

Changing a version: update this table, run the manual 360 px check and the render tests, and mention it in the PR.
