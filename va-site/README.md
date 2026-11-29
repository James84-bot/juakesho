# Keel Virtual Assistance: website

A static, six-page marketing site for a virtual assistance business. Plain HTML, CSS and JavaScript with no
framework, no build step and no paid services. It runs on any free static host.

```
va-site/
├── index.html          Home: hero, services, why choose, process, testimonials, FAQ, CTA
├── services.html       All five service categories, benefits, deliverables, request links
├── portfolio.html      Eight demonstration projects with a category filter
├── pricing.html        Three monthly plans, hourly option, comparison table, FAQ
├── about.html          Bio, mission, philosophy, values, skills
├── contact.html        Enquiry form, contact methods, hours, onboarding steps
├── 404.html            Not-found page (used automatically by GitHub Pages and Cloudflare Pages)
├── assets/
│   ├── css/main.css    All styles. Brand tokens (colours, fonts, spacing) at the top
│   ├── js/site.config.js   ← contact details, hours, pricing, sample flags (edit this first)
│   ├── js/main.js      Config binding, navigation, form handling, scroll effects
│   └── img/            Logo, favicon, icon sprite, social share image
├── partials/           Shared head, header and footer (copied into every page)
├── tools/sync_partials.py   Copies partials into pages after you edit them
├── robots.txt, sitemap.xml, site.webmanifest, _headers
```

## Brand system

| Token | Value | Use |
| --- | --- | --- |
| Paper | `#F5F1EA` | Page background |
| Ink | `#15211E` | Body text |
| Harbor | `#1C3F38` | Primary brand colour, dark sections |
| Kiln | `#B8492A` | The single action colour: main buttons, key marks (AA contrast with white) |
| Kiln light | `#F0A27F` | Accents on dark backgrounds |
| Linen | `#EBE5DA` | Alternate section background |

Type: **Fraunces** for headings, **Hanken Grotesk** for body text, **IBM Plex Mono** for small index labels. All
three load free from Google Fonts. The visual language is a ledger/index system: thin rules, numbered sections,
check marks and time stamps. The "photos" are the deliverables themselves (inbox, calendar, spreadsheet,
automation), built in HTML/CSS, so they stay sharp and add almost no page weight.

## Run locally

Any static server works. With Python (already on macOS and most Linux systems):

```bash
cd va-site
```

```bash
python3 -m http.server 8000
```

Then open <http://localhost:8000>. Opening the HTML files directly also works, but the form's URL preselection
and some browser features behave best over `http://`.

## Edit content

### 1. Contact details, hours, pricing: `assets/js/site.config.js`

Every page reads this file. Change the values and every matching spot on the site updates:

| Setting | What it changes |
| --- | --- |
| `businessName`, `tagline` | Name in header, footer and about page |
| `ownerName`, `ownerRole` | Portrait caption and About intro |
| `email` | All email links and the form's fallback |
| `whatsappNumber` | Every WhatsApp button. Digits only in international format, e.g. `254712345678` |
| `whatsappDisplay`, `whatsappMessage` | The number as shown, and the pre-filled first message |
| `linkedinUrl`, `linkedinHandle` | LinkedIn links |
| `bookingUrl` | Optional Calendly/Cal.com link. Empty hides the "Book a call" button |
| `timezoneLabel`, `hours`, `overlapNote`, `responseTime` | Availability table and response promises |
| `pricing`, `currencySymbol` | Every price on the pricing page |
| `pricingIsSample` | `true` shows the "Sample pricing" notice. Set `false` once prices are final |
| `testimonialsAreSample` | `true` shows "Sample" labels on testimonials. Set `false` once quotes are real |
| `showTestimonials` | `false` hides the testimonials section entirely |

In the HTML, `data-site="email"` marks a value filled from config, `data-site-href="whatsapp"` marks a link,
and `data-price="starter.monthly"` marks a price. You can add these attributes anywhere.

### 2. Business name in titles and search results

Page titles and meta descriptions are static HTML so search engines read them reliably. To rename the business,
find and replace `Keel` across `*.html`, `partials/*.html` and `site.webmanifest`, then run the sync script
(below). Also replace `https://www.yourdomain.com` with your real domain in all pages, `robots.txt` and
`sitemap.xml`.

### 3. Header, footer and navigation

Edit `partials/header.html`, `partials/footer.html` or `partials/head.html`, then run:

```bash
python3 tools/sync_partials.py
```

This copies them into every page between the `<!-- @header -->` style markers. Add `--check` to only report
pages that are out of date. Don't edit the content between the markers inside the pages directly: the next
sync overwrites it.

### 4. Text, services, plan features

Edit the HTML pages directly. Each section is commented (`<!-- HERO -->`, `<!-- 01 ADMIN -->`, etc.). Plan
features live in `pricing.html`; prices come from the config.

### 5. Your bio and photo

In `about.html`, replace the highlighted `[ ... ]` placeholder paragraphs with your own story. For the portrait,
save a 4:5 image as `assets/img/portrait.jpg` (about 800×1000, compressed under 150 KB) and replace the
`<div class="portrait__placeholder">…</div>` with the `<img>` line given in the comment just above it.

### 6. Testimonials and portfolio

The testimonials on the home page are clearly labelled placeholders. Replace each `<blockquote>` and
`<figcaption>` with a real client's words (with their permission), then set `testimonialsAreSample: false`.
Portfolio projects are labelled demonstrations. Keep that label on any project that isn't real client work.
To add a project, copy one `<article class="card work">` block; `data-category` controls which filter shows it
(`admin`, `sheets`, `social`, `research`, `automation`, space-separated).

### 7. Logo and colours

Logo files are in `assets/img/` (`logo-mark.svg`, `logo.svg`, `favicon.svg`). Replace them with your own SVGs
of the same names. Colours, fonts and spacing are CSS variables at the top of `assets/css/main.css`. Changing
`--harbor` and `--kiln` recolours the whole site. Re-export `og-image.png` (1200×630) if you change the brand.

## Contact form

Without any setup, the form validates input and then opens the visitor's email app with the message filled
in. Every form also has a "Send on WhatsApp instead" button.

For submissions that land straight in your inbox, create a free form endpoint and paste it into
`formEndpoint`:

- **Formspree** (free tier): create a form, then use `https://formspree.io/f/xxxxxxx`.
- **Web3Forms** (free): set `formEndpoint: "https://api.web3forms.com/submit"` and paste your access key into
  `web3formsAccessKey`.

The form includes a hidden spam trap field (`_gotcha`).

## Deploy for free

### Cloudflare Pages (recommended)

1. Push the repository to GitHub.
2. Cloudflare dashboard → Workers & Pages → Create → Pages → Connect to Git → choose the repository.
3. Framework preset: **None**. Build command: leave empty. Build output directory: `va-site`.
4. Deploy. Add your own domain under **Custom domains**. The `_headers` file adds caching and security headers.

### GitHub Pages

This repository already serves Pages from its root, so once this folder is on `main` the site is live at
`https://<user>.github.io/<repo>/va-site/`. To give the site its own address, copy the contents of `va-site/`
into a new repository, then go to Settings → Pages → Deploy from a branch → `main` / root. A custom domain can
be added on the same page (create a `CNAME` file with the domain).

### Netlify

Drag the `va-site` folder onto <https://app.netlify.com/drop>, or connect the repository with publish directory
`va-site` and no build command.

## Before launch checklist

- [ ] `site.config.js`: real email, WhatsApp number, LinkedIn, hours, prices
- [ ] `pricingIsSample` and `testimonialsAreSample` set correctly
- [ ] Bio placeholders on `about.html` replaced, portrait added
- [ ] `yourdomain.com` replaced everywhere (pages, `robots.txt`, `sitemap.xml`)
- [ ] Form endpoint set, or email fallback tested
- [ ] Test WhatsApp links on a phone
- [ ] Check every FAQ answer and policy (notice period, rollover, rates) matches how you actually work

## Accessibility and performance notes

- Semantic landmarks, skip link, one `h1` per page, labelled form fields with inline error messages,
  `aria-current` navigation, and keyboard-operable menu (Escape closes it).
- Text colour pairs meet WCAG AA contrast. Animations are disabled for visitors who set "reduce motion".
- No images are needed for the layout; icons are one inline SVG sprite. Total page weight is mostly the web
  fonts.
