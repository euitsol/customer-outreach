# AI agent

Write what the AI caller should talk about, then try it out by talking to it in your browser.

## What it is for

The AI agent holds a spoken conversation about a topic you choose. First you **test** it in the browser: you play the customer, nobody is phoned and nothing is sent or changed. Then it can **phone** you, and people who agreed to it.

## Write a script

1. Open **Calls**, then press **AI agent**.
2. Press **New script**. An example about a free website review is filled in: change it to suit you.
3. Fill in the **company you call for**, the **goal** and the **opening line**. These are required.
4. Add what to talk about, questions to ask, answers when people object, and things it must never say.
5. Choose a voice, the language and the longest call, then **Save script**.

Some rules are added for you, unless you change them (see below):

* It says in its first sentence that it is an AI assistant, and who it is calling for.
* If someone asks not to be called again, it apologises, notes it and ends the call.
* It only says what is in the script and the website check.
* It knows the person's name and business and asks for them by name, and it knows how your last AI call with them went.
* If the CRM has an email address for them, it asks whether that one is still right instead of asking for it. It only asks when there is none, or when the old one bounced.

## Change the AI instructions (system prompt)

Under the script's own fields, **AI instructions** holds every other text the AI is told: its rules, how it speaks, what it knows about the person, directions during the call, how the email afterwards is written, and calls by Claude. The changes count for this script only.

1. Open a script and unfold a group, for example **Main instructions**.
2. Change the text. To only add something, use **Your own extra instructions**.
3. Press **See everything the AI is told** to read the whole result before you save.
4. Press **Save script**, then test it in the browser or on your own phone.

* Empty a text to leave it out. The texts under **During the call** can't be missed: empty brings back the original.
* **Back to the original** undoes your changes to one text.
* Words like `{company}` or `{first_name}` are filled in when the call starts. **Words you can use** lists them.
* Names such as `end_call` and `send_report` are the actions the AI can use. Keep them, or it can't hang up or note the report.
* Keep the sentence that it is an AI assistant: in the EU people must be told. If it is gone you get a warning when you save.
* **When customers are recorded** can say it in your own words, for example "This call is recorded for training purposes."

## Talk to it

1. Choose a **script** on the right.
2. If you like, type a **company** and pick it from the list. The agent then knows the contact's name and email address and the confirmed problems from the [website check](/help/websites). If the website was not checked in the last 30 days, that happens first and takes about a minute.
3. Press **Start talking** and allow the microphone. The agent speaks first.
4. Talk normally. You can interrupt it. Try being busy, not interested, or asking a hard question.
5. Press **Hang up**, or let the agent end the call.

While you talk you see the words, and how long its last reply took.

## After the test

**See the whole conversation** opens the text, the result, the agent's own summary and what it would have done on a real call, such as sending the report. **What the agent was told** shows its full instructions, which helps when it says something you did not expect. Change the script and try again.

## Let it phone

1. Choose the **script**, as for a test.
2. Under **Let it phone**, choose **your phone** or **a person who agreed to calls**. Your phones are the ones listed under [Calls](/help/calls), *When someone calls*.
3. Press **Phone now**. The page shows whether it rings, is answered or is over. **Hang up** stops the call.
4. **See the whole conversation** opens what was said once the call is over.

* **On your own phone** it is a rehearsal: you play the company you chose, and nothing is sent or changed.
* **People** need permission for phone calls: open the person, **Consent**, **Phone calls**, **grant**. They are only called within your **calling hours** (see below).
* **Email about the conversation**: when they want the report, are interested or agree to a callback, the agent tells them they will get an email. The email is written after the call, from everything that was said, and **waits for your approval** in the [Outbox](/help/outbox). Read it, change it if you like, and press **Approve and send**. If they asked for the website report, its link is in it. People who said no to everything get no email. You can switch this off in the script.
* On your own phone, and in a browser test, the email is only shown in the conversation under **What it did**, some seconds after the call.
* You get a **task** instead when the address is new (it was only heard on the phone) or there is no report to send. A promised callback is always a task. Please do these soon: the person expects it.
* Someone who asks not to be called again is not called any more.
* The agent waits for them to say hello before it speaks (or about two seconds of silence).
* An answering machine gets no message: as soon as a recorded greeting is heard ("leave a message", "after the tone"), the call ends without a word and shows as *Answering machine*.
* During the call nothing is sent yet, so the agent says it *will* email the report; the email follows afterwards.
* One AI call at a time. These calls are real and cost money at Twilio and Google.

* **Which number they see**: calls come from the number shown on the page. A phone in another country may show a different one, because phone companies there can replace it. We cannot change that.

## Watch a call live

Under **Live** at the top of the page you see every AI call while it happens: whom it rings, how long it lasts and every word, a second or two after it is written down. You don't need to refresh. The words of the agent can appear a little before they are spoken.

* **Listen** lets you hear both sides while they talk. They can't hear you. Press it while the phone rings and the sound starts when they pick up; the next calls are heard too, until you press **Stop listening** or leave the page. Listening records nothing; recordings are below.
* If somebody asks, the agent says that the sound is not recorded, that the words are written down and that a colleague may be listening. In some countries and US states you must tell people beforehand that somebody listens: check this for the places you call, and add a sentence to the script's opening if you need it.
* **Always listen** (the box under **Live**) plays every call by itself while the page is open, without pressing Listen, with a ringing tone while the phone rings. Your browser remembers it. Browsers only play sound after you click on the page once, so click anywhere when it asks.
* Calls on which Claude itself talks can't be listened to.
* **Recordings** are kept on our own server (no charge) and play on the conversation's page right after the call. They are deleted after 30 days.
  * Calls to **your own phones** are always recorded, and the agent says nothing about it.
  * Calls to **customers** are recorded only if you tick *Record calls to customers too* under **Calling hours**. The agent then tells them in its first sentence, in the words of the script's **When customers are recorded** text. The law requires telling them (in Ireland and the UK, and some US states need everybody's agreement): keep that text in every script you use for recorded calls.
* **Hang up** ends the call at once.
* When the call is over, the result and what the agent did stay there until the next call. The lists below renew themselves.
* It shows calls started by anybody, planned calls and calls by Claude too.

## Plan calls to several people

The list shows what is still to come, with how many wait for a yes. Calls made in the last 7 days are under **Done**, folded away. Each call shows its script; pick another one from the list under the name to change it (ticked calls: **Use this script**). Long lists have pages.

**Answering machine or no answer**: the call is tried again by itself after 3 days, at most 2 more times. Change both under **Calling hours** (0 days: never). The new call shows on the list as *Try 2*, *Try 3*; remove it like any other. Tick several calls (or the box at the top for all) and press **They all said yes** (choose how they said it first) or **Remove** to do them in one go. **Past conversations** has tabs by result (spoke with someone, answering machine, no answer, they hung up).

1. Under **Planned calls**, choose the **script** and, if you like, a **time**. Without a time the first call starts in a moment.
2. Type a name, pick the person, and repeat for everyone you want to call. People who have not agreed to an AI call yet can be picked too: they wait on the list.
   You see where each person is and what time it is there. The place comes from the company in the CRM, or from the phone number when the CRM has none; the time comes from the phone number.
3. Press **Plan calls**. They are called one after the other.

The list shows what is planned, what a call is waiting for, and the result with **Open** for the conversation. **Remove** takes a call that has not started off the list. A call that cannot be made at its time, for example at the weekend, waits up to three days. **Pause all sending** also stops planned calls.

### People who have not agreed yet

They are on the list as **Waiting for their yes**, and the AI does not call them.

1. Press **Ask on WhatsApp**. It opens the chat with a message you can change before you send it. A landline is not on WhatsApp: ask by email or phone.
2. When they say yes, choose how they told you and press **They said yes**. This is saved as their permission, with your name. The AI then calls at the planned time, or as soon as possible within your calling hours.
3. When they say no, press **Remove**.

### They want another time

Press **Change time** under the call's time, choose the new date and hour, and press **Save time**. When their clock differs from yours, choose whether you typed the time **in their time** or **in our time**. It must be within your calling hours, on their clock. Change the time first and then press **They said yes**: if the planned time has already passed, the AI calls as soon as it can after the yes.

### Before you press They said yes

Press **They said yes** only after a real yes. People who opted out of your emails, WhatsApp messages or calls cannot be put on the list.

## Set your calling hours

Under **Calling hours** on the AI agent page, tick the days and set the times at which the AI may call people, then press **Save**. At first this is Monday to Friday, 9:00 to 18:00. **Calls per day** is the most AI calls in 24 hours, the agent and Claude together (at first 20); when it is reached, planned calls wait.

* The times count **where the person is**: 9:00 means 9:00 on their clock, not yours.
* A planned call outside these hours is not lost: it waits for the next open time.
* Your own phones can be called at any time.
* Some countries have rules about sales calls in the evening, at weekends and on public holidays. Check them before you choose longer hours. The AI does not know public holidays.

## Improve it with Claude

When Claude is connected ([API keys](/help/api-keys)) it can read all conversations, change scripts and plan calls. Ask for example: "Read the last five AI calls. Where did people lose interest? Suggest a better opening, and change the script when I agree."

## Phone calls by Claude

When Claude is connected to the CRM ([API keys](/help/api-keys)), it can phone somebody and do the talking itself, using one of your scripts. Ask for example: "Call my phone with the website review script."

* Claude may ring **your own phones** (listed under [Calls](/help/calls), *When someone calls*) at any time.
* It may ring **people who agreed to phone calls**, within your calling hours. Record their permission on their page: **Consent**, **Phone calls**, **grant**.
* Every call starts by saying that it is an AI assistant and who it calls for.
* Claude needs some seconds to think before each answer. If that takes long, the person hears "One moment, please."
* In Claude, allow the call tools without asking each time. Otherwise the person waits while you approve.
* When someone asks not to be called again, Claude cannot call them any more.
* These calls are real and cost money at Twilio. They appear in the list with the whole conversation.

## Good to know

* Use a headset. With speakers the agent can hear itself and stop talking.
* The sound goes to Google, which provides the AI. We keep only the text.
* On Google's free tier, Google may read and reuse what is said. The email address of the company you choose is sent along too. Do not mention private details in a test.
* The free tier allows only a few conversations a day. When it is used up, the page says so; try again the next day.
* **Reply wait** is how long you waited after you stopped talking. It is measured in your browser, so background noise makes it less exact.
* If a call was answered but the agent was not heard, the conversation page says so: ask whoever runs the server to check the caller service.
* **Twilio balance** at the top is what is left for calls and WhatsApp; it can be some minutes old and turns red when it is low. Google does not let us show its balance: open Google AI Studio and look under Billing. When either is used up, the agent stops working.
* If the page says the agent is not set up yet or cannot be reached, ask whoever runs the server.
