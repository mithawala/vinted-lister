# Vinted Auto-Lister

![Vinted Auto-Lister — drop photos, an AI agent turns them into Vinted listings](docs/banner.png)

Share everyday phone photos of clothes and get honest, good-looking Vinted
listings. An AI coding agent (e.g. GitHub Copilot) reads the labels, judges the
condition, writes the listing and asks Vinted for its recommended price. It
turns the photos into clean product shots: either the garment on a studio
backdrop, or an AI flat-lay of that exact garment in an environment you pick
(front, back and label). Both are checked so that nothing on the garment is
changed or hidden. You check everything on one page, then save drafts or
publish.

> **Unofficial.** Vinted has no public API. This project talks to Vinted's
> private web endpoints using your own logged-in session. Automating listings
> may violate Vinted's Terms of Service and can get your account rate-limited or
> suspended. Use at your own risk, keep volumes human, and default to drafts.

## What you do

1. Put the photos in `inbox/` (or paste them into Copilot Chat): one to a few
   per garment, any order. A photo of the size/brand label and close-ups of any
   flaws help.
2. Tell the agent, e.g. *"lägg upp dem som utkast"* / *"list these as drafts"*.
3. Open the studio at <http://127.0.0.1:8765/> (works on a phone too). Pick the
   environment for the AI photos (or a studio look per garment). Tap photos to
   add them to the listing or take them out, and drag them into the order you
   want (photo 1 is the cover). Check the title, price, package size and text.
   Then press **Spara som utkast på Vinted** or **Publicera direkt**, or **Spara
   alla som utkast** for the whole batch. Or just tell the agent to publish.
4. **Listings that are already published** can get new photos too. Give the
   agent the links, e.g. *"gör bilderna snyggare på de här annonserna"*. The
   listings show up in the studio under **Att granska** with the new photos.
   Pick the photos as above and press **Byt bilderna i annonsen** (or **Byt
   bilderna i alla N annonser**). The studio is the approval step because a
   published listing can't become a draft without being taken down.
5. **Edit a published listing** right in the studio: title, price, condition,
   size, package size, description or photos. The card shows what you changed
   ("Ändrat här: titel, pris"). Nothing reaches Vinted until you press **Spara
   ändringarna på Vinted**, and **Ångra ändringarna** discards them. Only what
   you changed is sent, so edits you made on Vinted itself stay. The listing is
   read back and checked afterwards. Edited a listing on Vinted directly? **Hämta
   från Vinted** updates the card.

The agent's full workflow lives in
[.github/skills/vinted-lister/SKILL.md](.github/skills/vinted-lister/SKILL.md).

## Honest photos

![Example with a synthetic test photo: phone photo, studio, AI backdrop and close-ups of the stain and pilling](docs/before-after.jpg)

Clean photos sell, but they must not mislead. **Studio photos** never touch the
garment:

- **The garment is never retouched.** It is cut out with a local segmentation
  model (BiRefNet via [rembg](https://github.com/danielgatis/rembg)) and pasted
  back from the original pixels. Only global light and colour are adjusted, the
  same for every pixel, like a camera setting. Pilling, stains and marks stay
  exactly as visible.
- **Nothing on the garment can disappear.** Holes in the cut-out mask (a logo,
  a stain) are refilled from the original, and the garment body is forced fully
  opaque so the backdrop never shows through it.
- **AI only makes the empty backdrops** (light oak floor, linen, concrete, white
  wall in [assets/backdrops](assets/backdrops)).

**AI product photos** go further. A photo of a jacket on a hanger rarely looks
good, so the agent can have an image model redraw *your photo of that exact
garment* as a flat-lay: front, back and label, in an environment you pick in
the studio (concrete & sunlight, oak & eucalyptus, marble & accessories, linen
& dried flowers, or a plain grey studio). They are allowed only when they are
faithful:

- The prompt is written from what your photos show (colours, panels, pockets,
  zips, prints, the exact label text and size), and it names the wear and flaws
  that must stay visible. It asks for nothing to be added, removed or made to
  look newer.
- The agent compares every image with your photo (label text letter for letter,
  logos, colour, pattern size, invented textures, hanger remnants, flaws) and
  regenerates or drops anything that differs. You can compare them yourself in
  the studio with one tap.
- On plain fabric (oxford, chambray), image models tend to draw a faint swirly
  texture that only shows when you zoom in. `vinted ai-import --plain` evens it
  out on the garment only. Seams, stitching, buttons and logos stay, and the
  background is untouched.
- Close-ups of flaws are never AI. They stay real crops of your photos.

Whichever photos you use:

- **Flaws get close-ups** cropped straight from the original photo, and the
  description names them.
- **Every listing starts with an unedited photo** of the whole garment (you
  choose the photos freely in the studio, so you can take it out). By default
  the description also says how the photos were made (backgrounds swapped, or
  AI-made from the seller's own photos), and decor in AI photos is always noted
  as not included.
- By default, listings with any AI image are **flagged as AI photos on
  Vinted**. Vinted recommends the flag but doesn't require it, so you can turn
  it and the line in the description off in **Inställningar**. The files
  always carry the IPTC AI tag ("composite with AI" for backdrops,
  "trained algorithmic media" for AI product photos).
- **No camera metadata** (GPS!) is uploaded.

| Style | Background | AI |
|---|---|---|
| AI-miljöer (Betong & solljus, Ekgolv & eukalyptus, Marmor & accessoarer, Linne & torkade blommor, Ljusgrå studio) | AI flat-lay of the garment: front, back, label | whole photo, made from your photo |
| Ljus studio (default) | off-white studio sweep with soft shadow | no |
| Ljusgrå studio / Varm beige | light grey / warm beige studio | no |
| Trägolv / Linne / Ljus betong | flat-lay surface | backdrop only |
| Vit vägg | wall, for garments photographed on a hanger | backdrop only |
| Originalfoto | the photo itself, light adjusted | no |

## Setup

Python 3.10+ and Microsoft Edge or Google Chrome (for the one-time login).

```powershell
# Windows
git clone https://github.com/mithawala/vinted-lister; cd vinted-lister
py -3.12 -m venv .venv            # or: uv venv --python 3.12 .venv
.venv\Scripts\pip install -e .
.venv\Scripts\vinted login        # log in once in the browser window that opens
```

```bash
# macOS / Linux
git clone https://github.com/mithawala/vinted-lister && cd vinted-lister
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/vinted login
```

`vinted login` opens a browser window with a separate profile; log in to Vinted
as usual and it closes by itself. The session is saved to `.env` (gitignored)
and refreshes automatically. If Vinted ends the session, it is removed and the
studio shows **Logga in på Vinted** again (or run `vinted login`). You can
also log in from the studio (**Logga in på Vinted**): the login window runs on
the PC and is streamed to the page, so it works from your phone.
(Alternative: `vinted auth import` with a DevTools "Copy as cURL".)

The first photo run downloads the cut-out model (~1 GB).

## Usage

The agent drives the CLI; you can use it by hand too:

```bash
vinted intake [photos|folders]      # copy chat photos into inbox/ (default: new chat images) and list it
vinted sheet                        # numbered contact sheets of the inbox (for grouping)
vinted new --slug rab-dunjacka-m --photo IMG_1.HEIC --photo IMG_2.HEIC \
  --roles front,label --poses flat,flat --file rab.json
vinted photos all                   # studio variants, close-ups, QA sheet per garment
vinted ai-status                    # AI photos per garment in the chosen environment
vinted ai-prompt <id> front         # reference photo + prompt for one AI photo (front/back/label)
vinted ai-import <id> front out.png # add a checked AI photo to the garment (--plain for plain fabric)
vinted price all                    # Vinted's recommended price + similar sold items
vinted studio                       # review page on http://127.0.0.1:8765/
vinted upload all                   # drafts on Vinted (add --publish to publish)
vinted publish all                  # publish the drafts
vinted import-live <links|ids>      # published listings -> studio (new photos, edits)
vinted update-live <id|all>         # send the new photos and studio edits to them
vinted sync-live <id|all>           # read them back after editing them on Vinted
vinted list | show <id>             # what's in products/
```

Lookups and live-ad management are still there:

```bash
vinted catalogs dunjacka            # category id + path (works offline from the cache)
vinted sizes --catalog 2536         # sizes for a category
vinted attributes 2536              # sizes, materials, package sizes for a category
vinted brands "ralph lauren"
vinted ads | item <id> | edit <id> --price 300 | reprice --brand X --from 350 --to 300
vinted draft --photo a.jpg --title ... --category ... # one-off draft without the studio
```

Titles and descriptions are written in whatever language you ask for
(Swedish by default for vinted.se).

### Pricing

By default the price is **Vinted's own recommendation**: the middle of the band
the upload form suggests for that category, brand, condition and photo,
rounded to 10 kr. Set `VINTED_PRICE_STRATEGY=premium` (top of the band) or
`quick` (bottom) in `.env`, and `VINTED_PRICE_ROUND` for the rounding. Prices
you set by hand are kept. Brand rules in `vinted/pricing.py` (`BRAND_PRICE`)
apply to shirts only.

Vinted gives no suggestion for brands it doesn't list. Then the band comes from
active listings of that brand in the same category, and the studio says so.
Such brands are sent as free text; Vinted often maps them to a hidden brand of
its own, and that id is saved with the first draft so later pricing uses
Vinted's recommendation.

### Settings

In `.env`: `VINTED_DOMAIN` (default `se`), `VINTED_PRICE_STRATEGY`,
`VINTED_PRICE_ROUND`, `VINTED_BROWSER` (browser for `vinted login`). In the
studio's **Inställningar**: default style, the photo note, whether listings
with AI images are flagged as AI on Vinted, and a fixed footer for every
description (e.g. "Rökfritt hem. Samfraktar gärna!").

## How it works

```
inbox/       you drop raw photos here (or `vinted intake` copies chat images)
products/    one folder per garment: originals, variants, close-ups, QA, product.json
vinted/      the Python package
  photos.py    cut-out, backdrops, global correction, close-ups, contact sheets
  aiphotos.py  environments and prompts for the AI product photos, plain-fabric smoothing
  products.py  product folders, photo choice and order per listing
  studio.py    local review server (web/index.html)
  lister.py    price, draft, publish, updates of listings already on Vinted
  client.py    Vinted web API (curl_cffi with Chrome TLS fingerprint)
  auth.py      `vinted login` via a real browser window
assets/      AI-generated empty backdrop plates
data/        cached category tree (display only; ids are resolved live)
posted/ review/  legacy one-off drafts / photos the agent was unsure about
```

Categories, brands, sizes, materials and package sizes are resolved against
Vinted's live upload-form endpoints at call time, per category. Category ids
are global across markets; `python tools/fetch_catalogs.py` refreshes the
display cache for your `VINTED_DOMAIN`.

## Security and privacy

- `.env`, photos, `products/`, `LISTINGS.md` and previews are gitignored.
- The studio listens on 127.0.0.1 only, checks the `Host` header and needs a
  secret token for every change, so other web pages cannot drive it. The token
  lives in your user profile (`%LOCALAPPDATA%\vinted-lister`, elsewhere
  `~/.local/share/vinted-lister`), so an open page keeps working when the
  studio restarts.
- The login window uses its own browser profile and then hands the session to
  this tool; token refreshes are locked across processes so Vinted never sees a
  reused refresh token.
- Type secrets into `.env` yourself; don't paste them into chat.

## Tests

```bash
pip install -e .[dev]
pytest
```
