"""Texts for warm-up emails: ordinary, short work emails with no links, images or tracking. Parts are
combined at random so no two days look the same."""
import random

SUBJECTS = [
    "Quick question", "Notes from today", "Following up on our chat", "Tuesday works?", "Small update",
    "Checking in", "Thoughts on the draft", "About next week", "Re-scheduling", "The figures you asked for",
    "Coffee next week?", "A couple of ideas", "Before Friday", "Agenda for the call", "Thanks for earlier",
    "One more thing", "Plan for the month", "Can you take a look?", "Update on the project", "Catch up soon?",
    "Timeline", "Feedback", "Your availability", "Short summary", "Next steps", "Meeting notes",
    "Invoice question", "Did this reach you?", "New idea for the website", "Weekly check-in",
]

OPENERS = [
    "Hope your week is going well.", "Hope you're keeping well.", "Thanks again for the chat earlier.",
    "Hope the day is treating you well.", "Just a quick one from me.", "Good to hear from you last week.",
    "Hope all is good on your side.", "I was thinking about what you said yesterday.",
]

BODIES = [
    "I've gone through the notes and I think we're mostly on the same page. Could you let me know if Thursday "
    "afternoon suits you to go over the last few points?",
    "I put together a short summary of where things stand. The main open item is the timeline for the second "
    "phase. What do you think is realistic?",
    "Would you have 15 minutes this week for a quick call? I'd like to get your view before we move ahead.",
    "I've updated the plan with the changes we talked about. Let me know if anything looks off to you.",
    "Just checking whether you had a chance to look at the draft. No rush, whenever suits.",
    "We had a good meeting with the team this morning and a few new ideas came up. I'll share the details when "
    "we speak next.",
    "Can you confirm the numbers for last month when you get a minute? I want to make sure we're working from "
    "the same figures.",
    "I'm putting the agenda together for next week. Is there anything you'd like me to add?",
    "Thanks for sending that over. I've had a first look and it reads well. A couple of small comments to follow.",
    "Are you around on Monday? It would be good to catch up on the project and plan the next few weeks.",
    "I wanted to share a quick update: the first part is done and we're starting on the next step tomorrow.",
    "Could you send me the latest version when it's ready? I'd like to have it before the call on Wednesday.",
    "I've been thinking about the website changes. I have two options in mind and would love your opinion.",
    "Just a reminder about the meeting on Thursday at 11. Let me know if the time still works for you.",
    "I spoke with the others and everyone is happy to go ahead. Shall we set a date to get started?",
    "Do you have any feedback on the proposal? Happy to adjust anything that doesn't quite fit.",
    "I found the document we were looking for. I'll bring it to the next meeting so we can go through it.",
    "Quick question: do you prefer a short call or should I put everything in an email?",
    "Things are moving along nicely here. I'll have more news by the end of the week.",
    "Would it make sense to move our call to later in the afternoon? Something came up in the morning.",
    "I've made a short list of what's left to do. Nothing major, but I want to make sure nothing slips.",
    "When you get a moment, could you have a look at the dates for next month and let me know what suits?",
    "It was great working on this with you. Let me know how you'd like to handle the next part.",
    "I'm finalising the plan today. Is there anything you think I should change before I send it round?",
]

CLOSERS = ["Thanks,", "Best,", "Talk soon,", "Kind regards,", "Cheers,", "Many thanks,", "All the best,", "Speak soon,"]

REPLIES = [
    "Thanks for getting back to me. That works for me.",
    "Great, thanks. I'll take a look and come back to you.",
    "Perfect, that sounds good. Talk soon.",
    "Thanks! Thursday is fine on my side.",
    "Appreciate it. I'll update the notes and share them later today.",
    "Good point. Let me check with the team and I'll confirm.",
    "Thanks for the quick reply. I'll send over the details tomorrow.",
    "Sounds good to me. Let's go with that.",
    "Lovely, thanks. I'll put it in the calendar.",
    "Thanks, that's really helpful.",
    "No problem at all, whenever suits you.",
    "Great to hear. Let me know if you need anything else from me.",
    "Thanks. I'll have a think and get back to you by the end of the week.",
    "That makes sense. I'll make the changes and send a new version.",
    "Brilliant, thank you. Speak then.",
]


def _greeting(name):
    name = (name or "").strip()
    return random.choice([f"Hi {name},", f"Hello {name},", f"Hey {name},"]) if name else random.choice(["Hi,", "Hello,", "Hi there,"])


def _sign(closer, sender):
    return f"{closer}\n{sender}" if sender else closer


def new_email(sender_first="", seed_first=""):
    """(subject, body) for a new warm-up thread."""
    parts = [_greeting(seed_first), ""]
    if random.random() < 0.6:
        parts.append(random.choice(OPENERS) + " " + random.choice(BODIES))
    else:
        parts.append(random.choice(BODIES))
    parts += ["", _sign(random.choice(CLOSERS), sender_first)]
    return random.choice(SUBJECTS), "\n".join(parts)


def reply_email(sender_first="", seed_first=""):
    """Body of a reply in an existing thread."""
    lines = [_greeting(seed_first), "", random.choice(REPLIES)] if random.random() < 0.7 else [random.choice(REPLIES)]
    return "\n".join(lines + ["", _sign(random.choice(CLOSERS), sender_first)])
