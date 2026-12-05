# Website Review: himaleireconnect.com and qsightai.com

Prepared for Kevin · Tested 17 November 2026

**In short:** both websites are well built and fast. A few problems may be costing you customers or Google visibility. This report covers each site separately. For each one you get the problems, ordered with the most valuable fix first, then what's already working well, and a one-page technical summary.

Each problem is tagged by what it costs you:
- **Costing you customers:** visitors leave, or don't trust you enough to get in touch.
- **Costing you SEO value:** Google can't find, read or rank your pages as well as it could.
- **Technical setup:** something that should be configured and isn't.

---
---

# Part 1: HimalEire Connect (himaleireconnect.com)

## What's going wrong, most valuable fix first

### 1. Your whole website is one page — *Costing you SEO value*
- **What we found:** Everything (the problem, how it works, sectors, enquiries) is on one page.
- **Why it matters:** Google shows one page per topic. A single page can only appear for a few searches, so employers searching for "hire Nepalese workers Ireland" or "overseas recruitment agency Ireland" have very little to find. This is the biggest limit on how many new employers reach you through Google.
- **What we suggest:** Give each service, sector and question its own page, and add a blog. Details are in the plan below.

### 2. The preview picture is poor when your link is shared — *Costing you customers*
- **What we found:** The picture shown when your site is shared on WhatsApp, LinkedIn or X is 2.1 MB and sits on a temporary address, not on your own site.
- **Why it matters:** Employers often get your link from someone else. A slow, missing or off-brand preview makes the link look less trustworthy before they've even clicked.
- **What we suggest:** Make one branded preview image (1200×630, under 300 KB) and host it on your own site.

### 3. Your pictures are too big — *Costing you customers*
- **What we found:** The logo is 644 KB, which is huge for a logo. The large picture at the top is 257 KB. Together, speed tools flag about 640–670 KB that could be saved.
- **Why it matters:** The site is fast on a good connection, but on a phone or slow connection, such as workers in Nepal, it loads more slowly than it needs to. Visitors who wait leave.
- **What we suggest:** Shrink the logo to under 50 KB and save pictures in a lighter format.

### 4. Three safety settings are switched off — *Technical setup*
- **What we found:** Security grade **C**. Three protective settings (Content-Security-Policy, X-Frame-Options and Permissions-Policy) are missing.
- **Why it matters:** Employers share business details with you. A weak security grade reduces trust and leaves the site open to some common attacks.
- **What we suggest:** Switch the three settings on in Cloudflare, which you already use. About an hour.

### 5. The page jumps around while loading — *Costing you customers*
- **What we found:** Content moves as the page loads (score 0.115, where under 0.1 is good).
- **Why it matters:** If a button moves just as someone taps it, they tap the wrong thing and may give up.
- **What we suggest:** Set a fixed size for each picture so nothing moves.

### 6. The page is slow to start in the US test — *Costing you SEO value*
- **What we found:** It took 0.69 seconds before anything began to appear (GTmetrix, tested from the US). Irish visitors are probably faster. The page is also set to never be stored (cached).
- **Why it matters:** Google rewards fast pages, and everything else waits on this.
- **What we suggest:** Turn on caching in Cloudflare.

### 7. Two photos have no description — *Costing you SEO value*
- **What we found:** The Nepal mountains and Irish fields photos have no text description.
- **Why it matters:** Google and screen readers can't tell what the pictures show, so they can't appear in image search.
- **What we suggest:** Add a short description to each photo.

### 8. Some text is hard to read — *Costing you customers*
- **What we found:** Some text colours don't stand out enough from the background (accessibility score 94).
- **Why it matters:** Visitors with weaker eyesight, or reading in bright sunlight, may not read it.
- **What we suggest:** Make those text colours darker or lighter.

## The multi-page plan (the fix for problem 1)

**How it works:** Generic pages build trust. Pages people search for bring in new visitors. Blog articles answer questions employers ask before they are ready to enquire, and link them through to your service pages.

| Page type | Page |
|---|---|
| Generic | Home · About us · How it works · Contact/Enquire · FAQ · Privacy and Terms |
| Pages people search for | Hire Nepalese workers in Ireland |
| | Overseas recruitment agency Ireland |
| | Employment permits for non-EEA workers (guide for employers) |
| | One page per sector: Hospitality · Construction · Agriculture · Manufacturing · Care |
| | Overseas nurse and care worker recruitment |
| Later | Case studies and testimonials |

**Blog ideas:**
1. How to hire non-EEA workers in Ireland, step by step
2. Employment permits explained: which one applies to your business?
3. Staff shortages in Irish hospitality, and how overseas hiring helps
4. What does it cost to recruit workers from abroad?
5. Checklist for employers before hiring overseas
6. Preparing for a new worker's arrival: accommodation and onboarding

*Please check permit and legal content against current Irish Government guidance before publishing, as the rules change.*

**Tips**
- One page, one main topic, each with its own title and description.
- Link pages to each other, and every blog article to its service page.
- Two articles a month is enough. Consistency matters more than volume.
- Add a sitemap and Google Search Console so Google finds every page.
- Set up a Google Business Profile and a LinkedIn company page, and link both to the site.
- Add an enquiry form that saves each request, so follow-up is easy.
- **Next step:** we can prepare a keyword list and the best keyword for each page.

## What's working well
- **The site is fast.** Desktop speed scored 96 out of 100, and the first picture shows in under half a second.
- **The basics are excellent.** Best Practices 100/100 and Search Engine basics 100/100.
- **Your page title and description are clear**, so Google understands what you do.
- **The connection is secure (HTTPS)** and the site is protected by Cloudflare.
- **Your email is protected** against people faking your address (SPF and DMARC are both set up).
- **The page is small and light:** 12 requests, 1.17 MB.

## Technical summary: HimalEire Connect

| # | Issue | Costs you | Fix | Time |
|---|---|---|---|---|
| 1 | Single-page site | SEO value | Multi-page structure and blog | Ongoing |
| 2 | Social preview image 2.1 MB on a temporary host | Customers | Branded 1200×630 image under 300 KB, self-hosted | 1 hr |
| 3 | Logo 644 KB; about 640–670 KB image savings flagged | Customers | Compress or use SVG, serve WebP/AVIF | 1 hr |
| 4 | Missing CSP, X-Frame-Options, Permissions-Policy (grade C) | Technical setup | Add headers at Cloudflare | 1 hr |
| 5 | Layout shift 0.115 (target under 0.1) | Customers | Set image width and height | 1 hr |
| 6 | Server response 687 ms (GTmetrix, US); HTML sent as `no-cache` | SEO value | Cache at Cloudflare | 30 min |
| 7 | Two images missing alt text | SEO value | Add descriptions | 15 min |
| 8 | Low text contrast | Customers | Adjust colours | 30 min |

**Scores:** Speed 96 (PageSpeed) / 82% (GTmetrix) · Accessibility 94 · Best Practices 100 · SEO 100 · Security C · TLS 1.3, certificate valid to 5 Jan 2027.

---
---

# Part 2: QSight (qsightai.com)

## What's going wrong, most valuable fix first

### 1. Your whole website is one page — *Costing you SEO value*
- **What we found:** The product, BOQ Converter, pricing, FAQ and the pilot sign-up are all on one page.
- **Why it matters:** Google shows one page per topic. Subcontractors searching for "tender pricing software" or "BOQ to Excel" have no dedicated page to land on. This is the biggest limit on how many new users find you through Google.
- **What we suggest:** Give each product, task and question its own page, and add a blog. Details are in the plan below.

### 2. Anyone could send fake emails that look like they come from @qsightai.com — *Costing you customers*
- **What we found:** The record that stops this (DMARC) was not detected. Your other email protection (SPF) is in place. Please confirm with a free DMARC checker before changing anything.
- **Why it matters:** You email prospects. Without DMARC, your messages are more likely to land in spam, and someone could pretend to be you.
- **What we suggest:** Add a DMARC record in your domain settings. About 15 minutes.

### 3. Google may take longer to read your page — *Costing you SEO value*
- **What we found:** The page is built in the visitor's browser (React), so what Google first receives is a 70 KB page that fills in after loading.
- **Why it matters:** Google may be slower to understand the page, or miss part of it. That holds back every page you add later.
- **What we suggest:** Have the pages prepared in advance (called pre-rendering). Your developer can do this.

### 4. Three safety settings are switched off — *Technical setup*
- **What we found:** Security grade **C**. Content-Security-Policy, X-Frame-Options and Permissions-Policy are missing.
- **Why it matters:** You ask contractors to upload tender documents. They need to see that you take security seriously.
- **What we suggest:** Switch the three settings on in Cloudflare. About an hour.

### 5. The preview picture is poor when your link is shared — *Costing you customers*
- **What we found:** The image is 2 MB and hosted at a temporary address.
- **Why it matters:** Shared links are a key way new people find you. A weak preview makes the link look less trustworthy.
- **What we suggest:** Make a branded preview image (1200×630, under 300 KB) on your own site.

### 6. Your logo is almost 1 MB, and it loads twice — *Costing you customers*
- **What we found:** The logo is 953 KB, used in the header and again in the footer.
- **Why it matters:** It is the heaviest file on your page, for a small icon. That slows the page for no benefit.
- **What we suggest:** Replace it with a light version (under 30 KB).

### 7. Pictures have no description — *Costing you SEO value*
- **What we found:** The logo and the big picture at the top have no text description.
- **Why it matters:** Google can't read the images, and visitors using screen readers miss them.
- **What we suggest:** Add short descriptions.

### 8. We have not yet tested the speed of this site — *Technical setup*
- **What we suggest:** We'll run the speed and accessibility tests and send you the results.

## The multi-page plan (the fix for problem 1)

**How it works:** Generic pages build trust. Pages people search for bring in new visitors. Blog articles answer questions subcontractors ask before they are ready to try a tool, and link them through to your product pages.

| Page type | Page |
|---|---|
| Generic | Home · About · Pricing · FAQ · Contact and pilot sign-up · Security and data handling · Privacy and Terms |
| Pages people search for | SmartQuote (product page) |
| | Tender risk review for subcontractors |
| | Tender pricing software |
| | BOQ Converter, plus BOQ to Excel and BOQ to PDF pages (these can live on boqconverter.com) |
| | Pages by trade: electrical, mechanical, groundworks and so on |
| Later | Case studies from the pilot |

**Blog ideas:**
1. How to price a tender as a subcontractor
2. The most common errors in a bill of quantities, and how to spot them
3. Scope gaps in tender packs: a checklist to run before you submit
4. How to convert a BOQ to Excel
5. What to look for in estimating software
6. A downloadable "Tender risk checklist" in return for an email address

**Tips**
- One page, one main topic, each with its own title and description.
- Link pages to each other, and every blog article to its product page.
- Two articles a month is enough. Consistency matters more than volume.
- Add a sitemap and Google Search Console so Google finds every page.
- Track which buttons ("Join the pilot", "See how it works") get clicked, to see what visitors respond to.
- **Next step:** we can prepare a keyword list and the best keyword for each page.

## What's working well
- **Modern, well-built site** behind Cloudflare, with a secure connection (HTTPS).
- **Your page title and description are clear.** Visitors and Google can tell what QSight does.
- **The main picture is well optimised** (51 KB), so that part loads fast.
- **The fonts don't hold up the page.**
- **Links to BOQ Converter open safely** in a new tab.
- **Enterprise Ireland and LEO Limerick logos are in the footer.** They help build trust, and they have descriptions.
- **The page tells Google which version is the main one** (a canonical tag), which avoids duplicate-page problems.
- **Your connection security is up to date**, and your SPF email protection is in place.

## Technical summary: QSight

| # | Issue | Costs you | Fix | Time |
|---|---|---|---|---|
| 1 | Single-page site | SEO value | Multi-page structure and blog | Ongoing |
| 2 | DMARC not detected (SPF present) | Customers | Add a DMARC record, start with `p=none` | 15 min |
| 3 | Page rendered in the browser (React) | SEO value | Pre-render pages | Developer task |
| 4 | Missing CSP, X-Frame-Options, Permissions-Policy (grade C) | Technical setup | Add headers at Cloudflare | 1 hr |
| 5 | Social preview image 2.05 MB on a temporary host | Customers | Branded 1200×630 image under 300 KB, self-hosted | 1 hr |
| 6 | Logo 953 KB, loaded twice | Customers | Compress or use SVG | 30 min |
| 7 | Images missing alt text | SEO value | Add descriptions | 15 min |
| 8 | Speed and accessibility not yet tested | Technical setup | Run PageSpeed and GTmetrix | We'll do this |

**Scores:** Security C · TLS 1.3, certificate valid to 1 Jan 2027 · SEO basics (title, description, canonical) present · speed and accessibility to follow.

---
---

## Limits of this review
- Automated tests only. We did not test the forms, sign-up flow or the BOQ Converter app by hand.
- Speed was tested from US servers on desktop. Mobile and Irish results may differ.
- Certificates normally renew automatically through Cloudflare. It is worth confirming.

We're happy to fix any of this for you. Reply and we'll send a short quote.

Kind regards,
[Your name]
EUITsols
