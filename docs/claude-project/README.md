# Setting up a claude.ai Project for the CRM

A Project gives every chat in it the same instructions, background knowledge and CRM connection, so you don't
have to explain the business each time. About 10 minutes.

## 1. An API key for Claude

In the panel: *Workspace > Users & API keys > API keys & Claude > Create a key*.

* Name it `claude.ai project`.
* Permissions: `read` and `write`. Add `send` only if Claude may email, WhatsApp, phone people or start
  campaigns from this Project (it still asks you first for every one, see the instructions).
* Copy the key: it is shown once.

## 2. Connect the CRM to claude.ai

*claude.ai > Settings > Connectors > Add custom connector*

* Name: `Outreach CRM`
* URL: `https://marketing.europeanit.academy/mcp`
* Authentication: the API key from step 1 as the bearer token.

If a CRM connector is already listed (for example "Europeanit MCP"), you can use that one and skip this step.

## 3. Create the Project

*claude.ai > Projects > Create project*

* Name: `EUITSols Outreach CRM`
* Description: `Leads, campaigns, website reports and AI calls for European IT Solutions.`

## 4. Instructions

Open the Project, *Set project instructions* (or *Edit* next to Instructions), and paste the whole of
[instructions.md](instructions.md).

## 5. Knowledge

Under *Project knowledge*, *Add content > Upload files*, and add:

| File | Why |
|---|---|
| [knowledge.md](knowledge.md) | The business, offer, scripts, call rules, people never to call, report style |
| [../MCP.md](../MCP.md) | What each CRM tool does |
| [../USER_GUIDE.md](../USER_GUIDE.md) | How the panel works, so Claude can tell you where to click |

Update `knowledge.md` here when something changes (a new script, a new rule) and upload it again.

## 6. Use it

In a chat inside the Project, open the tools menu (the sliders icon) and make sure the CRM connector is switched
on. Then try:

* "Daily briefing."
* "Review yesterday's AI calls and suggest script changes. Don't change anything yet."
* "Which Irish leads opened our emails this week and have a phone number? List them, don't plan calls."
* "Write a follow-up email to admin@loughcrew.com about the report and schedule it for Tuesday 10:00 Irish time."
  (needs the `send` permission)

Everything Claude changes is in the panel's *Audit log* with actor `mcp: claude.ai project`.
