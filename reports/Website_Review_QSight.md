# Website Review

Prepared for: Kevin
Company: QSight
Website: qsightai.com
Test date: 17 November 2026

**In short:** your website is well built, modern and very fast. A few small problems may be costing you sign-ups and Google visitors. We list them below, most valuable fix first.

Each problem has a tag showing what it costs you: **Customers** (visitors leave or don't trust you), **SEO value** (Google can't find or rank you as well as it could) or **Technical setup** (something that should be switched on isn't).

## What's going wrong, most valuable fix first

### 1. Your whole website is one page — *Costing you SEO value*
- **What's happening:** The product, BOQ Converter, pricing, FAQ and pilot sign-up are all on a single page.
- **Why it matters:** Someone searching for "tender pricing software" or "BOQ to Excel" has no page of its own to land on.
- **How to fix it:** Give each product and task its own page. See "One decision" below.

### 2. Someone could send fake emails in your name — *Costing you customers*
- **What's happening:** The setting that stops this (DMARC) wasn't detected. Your other protection (SPF) is in place. Please double-check with a free DMARC checker first.
- **Why it matters:** Your emails to prospects may land in spam, and someone could pretend to be you.
- **How to fix it:** Add the record in your domain settings. About 15 minutes.

### 3. Three safety settings are switched off — *Technical setup*
- **What's happening:** Your security grade is C because three protective settings are off.
- **Why it matters:** Contractors upload tender documents and need to see you take security seriously.
- **How to fix it:** Switch them on in Cloudflare. About an hour.

### 4. The preview picture is poor when your link is shared — *Costing you customers*
- **What's happening:** The picture shown when your link is shared is very large (2 MB) and stored on a temporary address.
- **Why it matters:** A slow or missing preview makes your link look less trustworthy.
- **How to fix it:** Use one branded image, hosted on your own site.

### 5. Your logo is almost 1 MB and loads twice — *Costing you customers*
- **What's happening:** The same 953 KB logo is loaded in the header and again in the footer. Speed tools say about 975 KB could be saved on images.
- **Why it matters:** It is the heaviest file on the page. The site is fast today, but this is what slows it down most, especially on phones.
- **How to fix it:** Replace it with a much lighter version.

### 6. Pictures have no description — *Costing you SEO value*
- **What's happening:** The logo and the large picture at the top have no text description.
- **Why it matters:** Google and screen readers can't tell what they show.
- **How to fix it:** Add a short description to each.

### 7. Some text is hard to read and headings are out of order — *Costing you customers*
- **What's happening:** Some text is too close in colour to its background, and some headings skip a level (for example, a small heading before a larger one).
- **Why it matters:** It's harder to read for some visitors, and it makes the page harder to follow for screen readers and Google.
- **How to fix it:** Adjust the text colours and put the headings in order.

> **How EUITSols can help:** Problems 3 to 7 are quick fixes. Our Websites & Online Stores service covers speed optimisation, accessibility, and maintenance & security.

## One decision that can change your website

Right now your website is a single page, and a single page can only do so much. If you turn it into a **multi-page website**, Google can show the right page to the right person. That can bring you more visitors and more pilot sign-ups.

- **Pages every business needs** build trust (About, Pricing, FAQ, Contact).
- **Pages people search for** bring in new visitors (one page per product or task).
- **Blog articles** answer subcontractors' questions and lead them to your product pages.

| Page type | Pages |
|---|---|
| Every business needs | Home · About · Pricing · FAQ · Contact and pilot sign-up · Security and data handling · Privacy and Terms |
| People search for | SmartQuote (product page) |
| | Tender risk review for subcontractors |
| | Tender pricing software |
| | BOQ Converter, with BOQ to Excel and BOQ to PDF pages (these can live on boqconverter.com) |
| | Pages by trade: electrical, mechanical, groundworks |
| Later | Case studies from the pilot |

**Blog ideas:**
1. How to price a tender as a subcontractor
2. The most common errors in a bill of quantities
3. Scope gaps in tender packs: a checklist before you submit
4. How to convert a BOQ to Excel
5. A downloadable "Tender risk checklist" in return for an email address

**Tips:** one main topic per page · link pages to each other · publish two articles a month · track which buttons visitors click.

> **How EUITSols can help:** Our Websites & Online Stores team can design and build your multi-page site. Our Design & Marketing team handles SEO and content marketing (including blog writing), so your new pages get found on Google.

## What's working well
- **Modern, well-built site,** protected by Cloudflare, with a secure connection (HTTPS).
- **Clear title and description,** so visitors and Google know what QSight does.
- **Very fast:** speed scored 99 on desktop and 98 on mobile. The main content appears in 0.4 seconds, and the page doesn't jump while loading.
- **Strong basics:** Best Practices 100/100 and Search Engine basics 100/100.
- **Well-optimised main picture** (51 KB), so that part loads fast.
- **Safe links:** BOQ Converter links open safely in a new tab.
- **Trust signals:** Enterprise Ireland and LEO Limerick logos in the footer, with descriptions.
- **Search basics in place:** a canonical tag tells Google which version of the page is the main one.
- **Up-to-date connection security** and SPF email protection.

## Technical summary

| # | Issue | Costs you | Fix | Time |
|---|---|---|---|---|
| 1 | Single-page site | SEO value | Multi-page structure and blog | Ongoing |
| 2 | DMARC not detected (SPF present) | Customers | Add a DMARC record, start with p=none | 15 min |
| 3 | Missing CSP, X-Frame-Options, Permissions-Policy (grade C) | Technical setup | Add headers at Cloudflare | 1 hr |
| 4 | Social preview image 2.05 MB, on a temporary host | Customers | Branded 1200×630 image under 300 KB, on your site | 1 hr |
| 5 | Logo 953 KB, loaded twice | Customers | Compress or use SVG | 30 min |
| 6 | Images missing alt text | SEO value | Add descriptions | 15 min |
| 7 | Low text contrast; headings not in order (accessibility 95) | Customers | Adjust colours, fix heading order | 1 hr |
| 8 | About 534 KB unused JavaScript; render-blocking files (about 140 ms); images without set width and height; missing source maps | Technical setup | Developer tidy-up | Developer task |

**Scores:** Speed 99 desktop / 98 mobile (PageSpeed) · GTmetrix grade A (Performance 89%, Structure 99%) · Accessibility 95 · Best Practices 100 · SEO 100 · Security C · TLS 1.3, certificate valid to 1 Jan 2027. Largest content appears in 0.4 s (PageSpeed, desktop) and 1.4 s (GTmetrix, US test); blocking time 0 ms; layout shift 0.

*About this review: automated tests only, from US servers, so we did not test the pilot sign-up form or the BOQ Converter app by hand. Certificates normally renew on their own through Cloudflare, but it is worth confirming.*

> **Ready to fix these? Talk to EUITSols.** Quote requests are answered within one business day, and the first consultation is free. Contact us at euitsols.com/contact or call or message us on +18172038735.

EUITSols – European IT Solutions
Irish IT company building websites, apps and AI solutions since 2009
Naas, Co. Kildare, Ireland · euitsols.com
