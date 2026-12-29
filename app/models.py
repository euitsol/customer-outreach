"""Database schema.

Three layers:

* CRM core      - people, companies, their channel identities (contact_points), consents, tags,
                 deals/pipelines, activities, tasks, custom field definitions.
* Engagement    - omnichannel conversations (email, WhatsApp, ...) and the channel accounts they
                 run through; raw provider webhooks are kept for idempotency and replay.
* Outreach      - campaigns with ordered steps; a person is *enrolled* in a campaign
                 (enrollments), each step delivery is a sequence message, engagement is logged as
                 events.

Platform tables: users, api_keys, audit_log, settings, schema_migrations (see app.migrations).

Conventions: timestamps are naive UTC; flexible per-record data lives in `attributes` (JSONB on
Postgres) and is described by `custom_fields`; join tables are explicit (person_tags, company_tags,
deal_people) so they can carry their own columns.
"""
from sqlalchemy import (
    Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, LargeBinary, Numeric, String, Table, Text,
    UniqueConstraint, func,
)
from sqlalchemy.orm import deferred, relationship

from app.clock import utcnow
from app.db import Base, BigID, JSONDict, JSONList


def _created():
    return Column(DateTime, default=utcnow, server_default=func.now(), nullable=False)


def _updated():
    return Column(DateTime, default=utcnow, onupdate=utcnow)


# ====================================================================== platform

class User(Base):
    """A person who signs in to the panel. Records are owned / assigned to users."""
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    email = Column(String(320), nullable=False, unique=True)
    name = Column(String(200))
    password_hash = Column(String(300))
    role = Column(String(20), nullable=False, default="member")       # owner | admin | member
    is_active = Column(Boolean, nullable=False, default=True)
    last_login_at = Column(DateTime)
    created_at = _created()
    updated_at = _updated()

    @property
    def label(self):
        return self.name or self.email


class ApiKey(Base):
    """Bearer keys for the REST API and the MCP server. Only a SHA-256 hash is stored."""
    __tablename__ = "api_keys"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    prefix = Column(String(16), nullable=False, index=True)           # shown in the UI to recognise a key
    key_hash = Column(String(64), nullable=False, unique=True)
    scopes = Column(JSONList, nullable=False, default=lambda: ["read", "write"])
    created_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    last_used_at = Column(DateTime)
    expires_at = Column(DateTime)
    revoked_at = Column(DateTime)
    created_at = _created()

    @property
    def active(self):
        from app.clock import utcnow as _now
        return self.revoked_at is None and (self.expires_at is None or self.expires_at > _now())


class AuditLog(Base):
    """Who changed what - panel users, API keys, the MCP server (Claude) and background jobs."""
    __tablename__ = "audit_log"
    id = Column(BigID, primary_key=True)
    actor_type = Column(String(20), nullable=False)                   # user | api | mcp | system
    actor_id = Column(String(64))
    actor_label = Column(String(200))
    action = Column(String(50), nullable=False)                       # create | update | delete | send | ...
    entity_type = Column(String(30), nullable=False)
    entity_id = Column(String(64))
    changes = Column(JSONDict)
    created_at = _created()

    __table_args__ = (
        Index("ix_audit_log_entity", "entity_type", "entity_id"),
        Index("ix_audit_log_created_at", "created_at"),
    )


class Setting(Base):
    __tablename__ = "settings"
    key = Column(String(100), primary_key=True)
    value = Column(Text)


class CustomField(Base):
    """Definition of an extra field; values live in the owning record's `attributes` JSON."""
    __tablename__ = "custom_fields"
    id = Column(Integer, primary_key=True)
    entity = Column(String(20), nullable=False)                       # person | company | deal
    key = Column(String(64), nullable=False)
    label = Column(String(200), nullable=False)
    field_type = Column(String(20), nullable=False, default="text")   # text|textarea|number|date|select|multiselect|checkbox|url
    options = Column(JSONList)                                        # choices for select / multiselect
    is_required = Column(Boolean, nullable=False, default=False)
    position = Column(Integer, nullable=False, default=0)
    created_at = _created()

    __table_args__ = (UniqueConstraint("entity", "key", name="uq_custom_fields_entity_key"),)


# ====================================================================== CRM core

person_tags = Table(
    "person_tags", Base.metadata,
    Column("person_id", Integer, ForeignKey("people.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True),
    Column("created_at", DateTime, default=utcnow),
)

company_tags = Table(
    "company_tags", Base.metadata,
    Column("company_id", Integer, ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True),
    Column("created_at", DateTime, default=utcnow),
)


class Tag(Base):
    __tablename__ = "tags"
    id = Column(Integer, primary_key=True)
    name = Column(String(100), unique=True, nullable=False)
    color = Column(String(20))
    created_at = _created()


class Company(Base):
    __tablename__ = "companies"
    id = Column(Integer, primary_key=True)
    name = Column(String(300), nullable=False)
    domain = Column(String(255), unique=True)                         # lower-case, no www.; NULL allowed many times
    website = Column(String(500))
    industry = Column(String(150))
    size = Column(String(50))                                         # 1-10, 11-50, ...
    phone = Column(String(50))
    country = Column(String(100))
    city = Column(String(150))
    address = Column(Text)
    description = Column(Text)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    attributes = Column(JSONDict, nullable=False, default=dict)
    created_at = _created()
    updated_at = _updated()

    owner = relationship("User")
    people = relationship("Person", back_populates="company", passive_deletes=True)
    tags = relationship("Tag", secondary=company_tags, order_by="Tag.name")

    __table_args__ = (Index("ix_companies_name", "name"),)


class Person(Base):
    """A real person (CRM contact). Can be enrolled in any number of campaigns."""
    __tablename__ = "people"
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="SET NULL"), index=True)
    first_name = Column(String(150))
    last_name = Column(String(150))
    job_title = Column(String(200))
    # Primary identities, mirrored from contact_points for fast lookups / sorting.
    email = Column(String(320), unique=True)                          # lower-case
    phone = Column(String(50), index=True)                            # E.164 when parseable
    lifecycle_stage = Column(String(30), nullable=False, default="lead", index=True)
    lead_status = Column(String(30))
    source = Column(String(100))
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    do_not_contact = Column(Boolean, nullable=False, default=False)
    attributes = Column(JSONDict, nullable=False, default=dict)
    last_contacted_at = Column(DateTime)
    last_activity_at = Column(DateTime, index=True)
    created_at = _created()
    updated_at = _updated()

    company = relationship("Company", back_populates="people")
    owner = relationship("User")
    tags = relationship("Tag", secondary=person_tags, order_by="Tag.name")
    contact_points = relationship("ContactPoint", back_populates="person", cascade="all, delete-orphan",
                                  passive_deletes=True, order_by="ContactPoint.id")
    consents = relationship("Consent", cascade="all, delete-orphan", passive_deletes=True)
    enrollments = relationship("Enrollment", back_populates="person", passive_deletes=True)

    @property
    def full_name(self):
        return f"{self.first_name or ''} {self.last_name or ''}".strip()

    @property
    def display_name(self):
        return self.full_name or self.email or self.phone or f"Person #{self.id}"


class ContactPoint(Base):
    """One way to reach a person: an email address, phone number, WhatsApp number, ...

    `value` is normalised (lower-case email, E.164 phone) and unique per kind, which is what lets
    an inbound email or WhatsApp message be matched to exactly one person.
    """
    __tablename__ = "contact_points"
    id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey("people.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String(20), nullable=False)                         # email | phone | whatsapp | linkedin | ...
    value = Column(String(320), nullable=False)
    label = Column(String(50))                                        # work | personal | mobile
    is_primary = Column(Boolean, nullable=False, default=False)
    status = Column(String(20), nullable=False, default="active")     # active | unverified | bounced | invalid
    verified_at = Column(DateTime)
    created_at = _created()
    updated_at = _updated()

    person = relationship("Person", back_populates="contact_points")

    __table_args__ = (UniqueConstraint("kind", "value", name="uq_contact_points_kind_value"),)


class Consent(Base):
    """Per-channel permission (email marketing, WhatsApp, SMS). Latest decision wins."""
    __tablename__ = "consents"
    id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey("people.id", ondelete="CASCADE"), nullable=False)
    channel = Column(String(20), nullable=False)                      # email | whatsapp | sms
    status = Column(String(20), nullable=False)                       # granted | revoked
    source = Column(String(200))
    recorded_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (UniqueConstraint("person_id", "channel", name="uq_consents_person_channel"),)


class Pipeline(Base):
    __tablename__ = "pipelines"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    is_default = Column(Boolean, nullable=False, default=False)
    position = Column(Integer, nullable=False, default=0)
    created_at = _created()

    stages = relationship("PipelineStage", back_populates="pipeline", order_by="PipelineStage.position",
                          cascade="all, delete-orphan", passive_deletes=True)


class PipelineStage(Base):
    __tablename__ = "pipeline_stages"
    id = Column(Integer, primary_key=True)
    pipeline_id = Column(Integer, ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    position = Column(Integer, nullable=False, default=0)
    probability = Column(Integer, nullable=False, default=0)          # 0-100, used for weighted forecast
    kind = Column(String(10), nullable=False, default="open")         # open | won | lost

    pipeline = relationship("Pipeline", back_populates="stages")


deal_people = Table(
    "deal_people", Base.metadata,
    Column("deal_id", Integer, ForeignKey("deals.id", ondelete="CASCADE"), primary_key=True),
    Column("person_id", Integer, ForeignKey("people.id", ondelete="CASCADE"), primary_key=True, index=True),
    Column("role", String(50)),                                       # decision maker, champion, ...
)


class Deal(Base):
    __tablename__ = "deals"
    id = Column(Integer, primary_key=True)
    title = Column(String(300), nullable=False)
    pipeline_id = Column(Integer, ForeignKey("pipelines.id", ondelete="RESTRICT"), nullable=False, index=True)
    stage_id = Column(Integer, ForeignKey("pipeline_stages.id", ondelete="RESTRICT"), nullable=False, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="SET NULL"), index=True)
    person_id = Column(Integer, ForeignKey("people.id", ondelete="SET NULL"), index=True)  # main contact
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    amount = Column(Numeric(14, 2))
    currency = Column(String(3), nullable=False, default="EUR")
    status = Column(String(10), nullable=False, default="open", index=True)  # open | won | lost
    expected_close_date = Column(Date)
    closed_at = Column(DateTime)
    lost_reason = Column(String(300))
    source = Column(String(100))
    attributes = Column(JSONDict, nullable=False, default=dict)
    stage_changed_at = Column(DateTime)
    created_at = _created()
    updated_at = _updated()

    pipeline = relationship("Pipeline")
    stage = relationship("PipelineStage")
    company = relationship("Company")
    person = relationship("Person")
    owner = relationship("User")
    people = relationship("Person", secondary=deal_people)


class Activity(Base):
    """Something that happened with a person / company / deal: note, call, meeting, logged message."""
    __tablename__ = "activities"
    id = Column(Integer, primary_key=True)
    kind = Column(String(20), nullable=False)                         # note | call | meeting | email | whatsapp | system
    subject = Column(String(300))
    body = Column(Text)
    person_id = Column(Integer, ForeignKey("people.id", ondelete="CASCADE"))
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    deal_id = Column(Integer, ForeignKey("deals.id", ondelete="CASCADE"), index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    occurred_at = Column(DateTime, nullable=False, default=utcnow)
    duration_minutes = Column(Integer)
    outcome = Column(String(50))
    meta = Column(JSONDict)
    created_at = _created()

    person = relationship("Person")
    company = relationship("Company")
    deal = relationship("Deal")
    user = relationship("User")

    __table_args__ = (Index("ix_activities_person_occurred", "person_id", "occurred_at"),)


class Task(Base):
    __tablename__ = "tasks"
    id = Column(Integer, primary_key=True)
    title = Column(String(300), nullable=False)
    notes = Column(Text)
    status = Column(String(15), nullable=False, default="open")       # open | done | cancelled
    priority = Column(String(10), nullable=False, default="normal")   # low | normal | high
    due_at = Column(DateTime)
    completed_at = Column(DateTime)
    assignee_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    person_id = Column(Integer, ForeignKey("people.id", ondelete="CASCADE"), index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    deal_id = Column(Integer, ForeignKey("deals.id", ondelete="CASCADE"), index=True)
    created_at = _created()
    updated_at = _updated()

    assignee = relationship("User", foreign_keys=[assignee_id])
    person = relationship("Person")
    company = relationship("Company")
    deal = relationship("Deal")

    __table_args__ = (Index("ix_tasks_status_due", "status", "due_at"),)


# ====================================================================== engagement (omnichannel)

class ChannelAccount(Base):
    """A connected sending/receiving account: the SMTP mailbox, a WhatsApp Business number, ...

    Secrets (passwords, access tokens) stay in the environment; this row holds identity, non-secret
    configuration and health.
    """
    __tablename__ = "channel_accounts"
    id = Column(Integer, primary_key=True)
    kind = Column(String(20), nullable=False)                         # email | whatsapp | sms
    name = Column(String(200), nullable=False)
    address = Column(String(320))                                     # from-address or display phone number
    external_id = Column(String(200))                                 # e.g. WhatsApp phone_number_id
    config = Column(JSONDict, nullable=False, default=dict)
    status = Column(String(20), nullable=False, default="active")     # active | disabled | error
    last_error = Column(Text)
    is_default = Column(Boolean, nullable=False, default=False)
    created_at = _created()
    updated_at = _updated()

    __table_args__ = (UniqueConstraint("kind", "external_id", name="uq_channel_accounts_kind_external"),)


class Mailbox(Base):
    """A mailbox that sends email over SMTP and, if IMAP is set, is watched for replies and bounces.

    Any number can be active; a campaign picks which ones it rotates through. The row flagged
    `from_env` uses the SMTP_* / IMAP_* values from .env instead of its own credentials. Passwords of
    the other rows are stored here and never shown again (see app.mailboxes).
    """
    __tablename__ = "mailboxes"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    email = Column(String(320), nullable=False, unique=True)          # From address, lower case
    smtp_host = Column(String(300))
    smtp_port = Column(Integer, default=587)
    smtp_user = Column(String(320))                                   # blank = the email address
    smtp_password = Column(Text)
    imap_host = Column(String(300))                                   # blank = replies not watched
    imap_port = Column(Integer, default=993)
    imap_user = Column(String(320))                                   # blank = the SMTP user
    imap_password = Column(Text)                                      # blank = the SMTP password
    daily_limit = Column(Integer)                                     # emails per day from this mailbox (None = no limit)
    status = Column(String(20), nullable=False, default="active")     # active | disabled
    from_env = Column(Boolean, nullable=False, default=False)
    imap_last_uid = Column(String(40))
    imap_uidvalidity = Column(String(100))
    reply_status = Column(String(500))
    # Warm-up: a volume ramp (today's limit = start + increase per day, up to target) and/or daily
    # warm-up emails to the team's own seed addresses (see app.warmup).
    warmup_enabled = Column(Boolean, nullable=False, default=False)     # ramp on
    warmup_start_date = Column(Date)                                    # day 0 of the ramp (local date)
    warmup_start_limit = Column(Integer)
    warmup_increase = Column(Integer)                                   # added to the limit each day
    warmup_target = Column(Integer)
    warmup_seed = Column(Boolean, nullable=False, default=False)        # send warm-up emails to the seed list
    warmup_planned_on = Column(Date)                                    # local day the warm-up emails were planned
    warmup_note = Column(String(300))                                   # last automatic slow-down
    created_at = _created()
    updated_at = _updated()


class WarmupSeed(Base):
    """One of the team's own addresses that receives warm-up emails; people read and sometimes answer them."""
    __tablename__ = "warmup_seeds"
    id = Column(Integer, primary_key=True)
    email = Column(String(320), nullable=False, unique=True)          # lower case
    name = Column(String(200))
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = _created()


class WarmupText(Base):
    """A warm-up message written by the team (or by Claude over MCP); the planner picks one at random.
    kind "new" starts a thread, "reply" answers a seed. {{first_name}} / {{sender_first_name}} are filled in."""
    __tablename__ = "warmup_texts"
    id = Column(Integer, primary_key=True)
    kind = Column(String(10), nullable=False, default="new")          # new | reply
    subject = Column(String(200))                                     # not used for replies ("Re: ...")
    body = Column(Text, nullable=False)
    times_used = Column(Integer, nullable=False, default=0)
    last_used_at = Column(DateTime)
    created_at = _created()


class WarmupEmail(Base):
    """A warm-up email: planned / sent from a mailbox to one or more seed addresses, or a seed's reply that
    came back."""
    __tablename__ = "warmup_emails"
    id = Column(BigID, primary_key=True)
    mailbox_id = Column(Integer, ForeignKey("mailboxes.id", ondelete="CASCADE"), nullable=False, index=True)
    seed_id = Column(Integer, ForeignKey("warmup_seeds.id", ondelete="SET NULL"), index=True)
    seed_email = Column(String(320))                                  # first (or only) recipient / the sender
    recipients = Column(Text)                                         # all To addresses, comma separated
    recipient_count = Column(Integer, nullable=False, default=1)      # counts against the mailbox's limit
    text_id = Column(Integer, ForeignKey("warmup_texts.id", ondelete="SET NULL"))  # library message used
    direction = Column(String(3), nullable=False, default="out")      # out | in
    kind = Column(String(10), nullable=False, default="new")          # new | reply (ours) | inbound (theirs)
    status = Column(String(10), nullable=False, default="planned")    # planned | sent | failed | skipped | received
    subject = Column(String(500))
    body = Column(Text)
    scheduled_at = Column(DateTime)
    sent_at = Column(DateTime)
    message_id = Column(String(300), index=True)
    in_reply_to = Column(String(300))
    thread_id = Column(String(300), index=True)                       # Message-ID of the first email in the thread
    error = Column(Text)
    created_at = _created()

    mailbox = relationship("Mailbox")
    seed = relationship("WarmupSeed")

    @property
    def recipient_list(self):
        return [a.strip() for a in (self.recipients or self.seed_email or "").split(",") if a.strip()]

    __table_args__ = (Index("ix_warmup_emails_status_scheduled", "status", "scheduled_at"),)


class Conversation(Base):
    """A thread with one person on one channel (the shared inbox)."""
    __tablename__ = "conversations"
    id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey("people.id", ondelete="CASCADE"), nullable=False, index=True)
    channel_account_id = Column(Integer, ForeignKey("channel_accounts.id", ondelete="SET NULL"), index=True)
    channel = Column(String(20), nullable=False)
    subject = Column(String(500))
    status = Column(String(15), nullable=False, default="open")       # open | pending | closed
    assignee_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    external_thread_id = Column(String(500), index=True)              # root Message-ID / provider thread
    unread_count = Column(Integer, nullable=False, default=0)
    last_message_at = Column(DateTime)
    last_inbound_at = Column(DateTime)                                # WhatsApp 24h service window
    created_at = _created()
    updated_at = _updated()

    person = relationship("Person")
    channel_account = relationship("ChannelAccount")
    assignee = relationship("User")
    messages = relationship("ConversationMessage", back_populates="conversation", passive_deletes=True,
                            order_by="ConversationMessage.id")

    __table_args__ = (Index("ix_conversations_status_last", "status", "last_message_at"),)


class ConversationMessage(Base):
    __tablename__ = "conversation_messages"
    id = Column(BigID, primary_key=True)
    conversation_id = Column(Integer, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False)
    direction = Column(String(3), nullable=False)                     # in | out
    channel = Column(String(20), nullable=False)
    sender = Column(String(320))
    recipient = Column(String(320))
    subject = Column(String(500))
    body = Column(Text)
    status = Column(String(15), nullable=False, default="received")   # received|queued|sent|delivered|read|failed
    external_id = Column(String(300))                                 # Message-ID / wamid
    error = Column(Text)
    # A campaign email is stored once, on the sequence message; the inbox links to it.
    sequence_message_id = Column(Integer, ForeignKey("messages.id", ondelete="SET NULL"))
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    meta = Column(JSONDict)
    sent_at = Column(DateTime)
    delivered_at = Column(DateTime)
    read_at = Column(DateTime)
    created_at = _created()

    conversation = relationship("Conversation", back_populates="messages")
    sequence_message = relationship("Message")
    user = relationship("User")

    __table_args__ = (
        UniqueConstraint("channel", "external_id", name="uq_conversation_messages_channel_external"),
        Index("ix_conversation_messages_conversation", "conversation_id", "id"),
    )


class ScheduledEmail(Base):
    """A one-to-one email that goes out later (crm/scheduled.py). Once sent it is a normal message in the
    person's thread; this row keeps the plan and the outcome."""
    __tablename__ = "scheduled_emails"
    id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey("people.id", ondelete="CASCADE"), nullable=False, index=True)
    mailbox_id = Column(Integer, ForeignKey("mailboxes.id", ondelete="SET NULL"))   # empty = the thread's mailbox
    subject = Column(String(500))                                     # empty = answer the current thread
    body = Column(Text, nullable=False)                               # plain text or a designed HTML email
    send_at = Column(DateTime, nullable=False)
    only_if_no_reply = Column(Boolean, nullable=False, default=False)  # skip when the person wrote in the meantime
    status = Column(String(15), nullable=False, default="scheduled")  # draft|scheduled|sending|sent|skipped|failed|cancelled
    attempts = Column(Integer, nullable=False, default=0)
    error = Column(Text)
    sent_at = Column(DateTime)
    conversation_message_id = Column(BigID, ForeignKey("conversation_messages.id", ondelete="SET NULL"))
    created_by = Column(String(200))                                  # who planned it, e.g. "mcp: <key name>"
    created_at = _created()
    updated_at = _updated()

    person = relationship("Person")
    mailbox = relationship("Mailbox")

    __table_args__ = (Index("ix_scheduled_emails_status_send", "status", "send_at"),)


class MediaFile(Base):
    """A file attached to an outgoing message (WhatsApp image, document, ...). Kept in the database so it
    is backed up with everything else; Twilio downloads it from the public /t/m/<token>/<name> address."""
    __tablename__ = "media_files"
    id = Column(Integer, primary_key=True)
    token = Column(String(64), nullable=False)                        # unguessable part of the public URL
    filename = Column(String(255), nullable=False)
    content_type = Column(String(100), nullable=False)
    size = Column(Integer, nullable=False)
    data = deferred(Column(LargeBinary, nullable=False))
    conversation_message_id = Column(BigID, ForeignKey("conversation_messages.id", ondelete="CASCADE"), index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    created_at = _created()

    __table_args__ = (UniqueConstraint("token", name="uq_media_files_token"),)


class WebhookEvent(Base):
    """Raw inbound provider callbacks. Unique (provider, external_id) makes retries idempotent."""
    __tablename__ = "webhook_events"
    id = Column(BigID, primary_key=True)
    provider = Column(String(30), nullable=False)
    external_id = Column(String(200), nullable=False)
    event_type = Column(String(50))
    payload = Column(JSONDict)
    status = Column(String(15), nullable=False, default="received")   # received | processed | failed | ignored
    error = Column(Text)
    received_at = Column(DateTime, nullable=False, default=utcnow, index=True)
    processed_at = Column(DateTime)

    __table_args__ = (UniqueConstraint("provider", "external_id", name="uq_webhook_events_provider_external"),)


class Call(Base):
    """A phone call through Twilio Voice: placed from the panel's softphone (out) or received on our number
    (in). `person_id` is empty when the other number isn't anyone in the CRM. An outgoing row is created
    before the browser dials, so only approved numbers connect."""
    __tablename__ = "calls"
    id = Column(Integer, primary_key=True)
    direction = Column(String(3), nullable=False, default="out")      # out | in
    person_id = Column(Integer, ForeignKey("people.id", ondelete="SET NULL"), index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    to_number = Column(String(50), nullable=False)                    # E.164 (in: our number)
    from_number = Column(String(50))                                  # out: our caller ID; in: who called
    # initiated | ringing | in-progress | completed | busy | no-answer | failed | canceled
    status = Column(String(15), nullable=False, default="initiated")
    external_id = Column(String(64))                                  # Twilio CallSid (out: browser leg; in: the caller's leg)
    duration_seconds = Column(Integer)
    note = Column(Text)
    error = Column(Text)
    started_at = Column(DateTime, nullable=False, default=utcnow)
    answered_at = Column(DateTime)
    ended_at = Column(DateTime)
    created_at = _created()

    person = relationship("Person")
    user = relationship("User")

    @property
    def number(self):
        """The other party: who we rang, or who rang us."""
        return self.from_number if self.direction == "in" else self.to_number

    __table_args__ = (
        UniqueConstraint("external_id", name="uq_calls_external_id"),
        Index("ix_calls_started", "started_at"),
    )


class CallScript(Base):
    """What the AI agent is told to talk about on a call: written by the team, one per topic."""
    __tablename__ = "call_scripts"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    caller_company = Column(String(200), nullable=False)              # who the agent says it is calling for
    goal = Column(Text, nullable=False)
    opening = Column(Text, nullable=False)
    talking_points = Column(Text)
    questions = Column(Text)
    objections = Column(Text)                                         # what to answer when they push back
    never_say = Column(Text)
    voice = Column(String(50), nullable=False, default="Kore")
    language = Column(String(20), nullable=False, default="en-GB")
    max_minutes = Column(Integer, nullable=False, default=5)
    email_after = Column(Boolean, nullable=False, default=True)       # promise and send a summary email after a call
    prompts = Column(JSONDict)                                        # own wording of the AI's instructions, see call_prompts
    created_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    created_at = _created()
    updated_at = _updated()

    __table_args__ = (UniqueConstraint("name", name="uq_call_scripts_name"),)


class AgentCall(Base):
    """One conversation with an AI. Without `call_id` it is a test: a panel user plays the customer in the browser,
    nobody is phoned and the agent's actions are written down, not carried out. With `call_id` it is a real phone
    call: by the agent itself, or (`by_claude`) one on which Claude decides over MCP what is said."""
    __tablename__ = "agent_calls"
    id = Column(Integer, primary_key=True)
    script_id = Column(Integer, ForeignKey("call_scripts.id", ondelete="SET NULL"), index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="SET NULL"), index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    status = Column(String(15), nullable=False, default="waiting")    # waiting | live | completed | failed
    ticket_hash = Column(String(64), nullable=False)                  # lets one sound connection join, once; "" = Claude, no sound
    brief = Column(Text, nullable=False)                              # exactly what the agent was told
    voice = Column(String(50), nullable=False)
    language = Column(String(20), nullable=False)
    max_minutes = Column(Integer, nullable=False)
    transcript = Column(JSONList, nullable=False, default=list)       # [{who: agent | person, text}]
    actions = Column(JSONList, nullable=False, default=list)          # [{name, args, text}]
    outcome = Column(String(30))                                      # what the agent reported, or how it stopped
    summary = Column(Text)
    reply_ms = Column(Integer)                                        # median wait for the agent's answer
    error = Column(Text)
    call_id = Column(Integer, ForeignKey("calls.id", ondelete="SET NULL"), index=True)
    turn = Column(String(10))                                         # phone: dialling | person | agent | over (agent's own: dialling | over)
    created_at = _created()
    started_at = Column(DateTime)
    ended_at = Column(DateTime)

    script = relationship("CallScript")
    company = relationship("Company")
    user = relationship("User")
    call = relationship("Call")

    @property
    def by_claude(self):
        return self.call_id is not None and not self.ticket_hash

    @property
    def seconds(self):
        return int((self.ended_at - self.started_at).total_seconds()) if self.started_at and self.ended_at else None


class PlannedCall(Base):
    """A phone call the AI agent makes later (crm/planned_calls.py), to a person or one of our own phones. The worker
    places it; the conversation is then the `agent_calls` row."""
    __tablename__ = "planned_calls"
    id = Column(Integer, primary_key=True)
    script_id = Column(Integer, ForeignKey("call_scripts.id", ondelete="CASCADE"), nullable=False, index=True)
    person_id = Column(Integer, ForeignKey("people.id", ondelete="CASCADE"), index=True)
    own_phone = Column(String(50))                                    # instead of a person: a rehearsal
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="SET NULL"))   # own phone: the customer we play
    call_at = Column(DateTime, nullable=False)
    status = Column(String(15), nullable=False, default="planned")    # waiting (for their yes)|planned|calling|called|skipped|failed|cancelled
    note = Column(Text)                                               # what it waits for, or why it was not made
    agent_call_id = Column(Integer, ForeignKey("agent_calls.id", ondelete="SET NULL"))
    attempt = Column(Integer, nullable=False, default=1)              # 2, 3...: tried again after a machine or no answer
    followed_up = Column(Boolean, nullable=False, default=False)      # the next try was planned (or not wanted)
    created_by = Column(String(200))
    created_at = _created()
    updated_at = _updated()

    script = relationship("CallScript")
    person = relationship("Person")
    company = relationship("Company")
    agent_call = relationship("AgentCall")

    __table_args__ = (Index("ix_planned_calls_status_at", "status", "call_at"),)


# ====================================================================== outreach (campaigns)

class Campaign(Base):
    __tablename__ = "campaigns"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    description = Column(Text)
    channel = Column(String(20), nullable=False, default="email")
    # draft | active | paused | archived.  `is_active` is kept in sync for old data.
    status = Column(String(20), default="draft", index=True)
    is_active = Column(Boolean, default=False)
    start_at = Column(DateTime, nullable=True)          # don't send the first email before this
    daily_limit = Column(Integer, nullable=True)        # per-campaign cap (None = global only)
    min_delay = Column(Integer, nullable=True)          # seconds between emails (None = global)
    max_delay = Column(Integer, nullable=True)
    track_opens = Column(Boolean, default=True)
    track_clicks = Column(Boolean, default=True)
    sender_name = Column(String(200), nullable=True)
    reply_to = Column(String(300), nullable=True)
    mailbox_ids = Column(JSONList)                      # mailboxes this campaign rotates through (empty = the default one)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    created_at = Column(DateTime, server_default=func.now())
    updated_at = _updated()

    enrollments = relationship("Enrollment", back_populates="campaign", passive_deletes=True)
    steps = relationship("CampaignStep", back_populates="campaign",
                         order_by="CampaignStep.position", cascade="all, delete-orphan", passive_deletes=True)
    owner = relationship("User")


class CampaignStep(Base):
    """One email in a campaign's sequence (stage)."""
    __tablename__ = "campaign_steps"
    id = Column(Integer, primary_key=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True)
    position = Column(Integer, nullable=False)          # 1-based
    name = Column(String(200))
    subject = Column(Text)                              # empty on follow-ups => "Re: <first subject>"
    body = Column(Text)
    delay_hours = Column(Integer, default=0)            # wait after the previous stage was sent
    wa_template = Column(String(100))                   # WhatsApp campaigns: Twilio Content SID (HX...); `body` = its values
    created_at = Column(DateTime, server_default=func.now())

    campaign = relationship("Campaign", back_populates="steps")

    @property
    def delay_days_part(self):
        return (self.delay_hours or 0) // 24

    @property
    def delay_hours_part(self):
        return (self.delay_hours or 0) % 24


class Enrollment(Base):
    """A person's membership of one campaign, and where they are in its sequence.

    `email` is the address this sequence sends to (normally the person's primary email).
    `variables` holds campaign-specific merge fields (research notes, offer, ...); person and
    company fields are merged in on top at render time.
    """
    __tablename__ = "enrollments"
    id = Column(Integer, primary_key=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True)
    person_id = Column(Integer, ForeignKey("people.id", ondelete="CASCADE"), nullable=False, index=True)
    email = Column(String(320), nullable=False, index=True)
    priority = Column(String(50))
    variables = Column(JSONDict)

    send_flag = Column(Boolean, default=True)           # False = paused for this enrollment
    needs_verification = Column(Boolean, default=False)
    unsubscribed = Column(Boolean, default=False)
    replied = Column(Boolean, default=False)
    bounced = Column(Boolean, default=False)

    stage = Column(Integer, default=0)                  # position of the last completed stage
    message_id = Column(String(300), nullable=True)     # RFC Message-ID of stage 1 (for threading)
    next_due_at = Column(DateTime, nullable=True, index=True)  # NULL = due immediately
    last_step_at = Column(DateTime, nullable=True)      # when the previous stage was sent/skipped

    created_at = Column(DateTime, server_default=func.now())
    updated_at = _updated()

    campaign = relationship("Campaign", back_populates="enrollments")
    person = relationship("Person", back_populates="enrollments")
    messages = relationship("Message", back_populates="enrollment", cascade="all, delete-orphan",
                            passive_deletes=True)

    __table_args__ = (
        Index("ix_enrollments_campaign_email", "campaign_id", "email"),
        UniqueConstraint("campaign_id", "person_id", name="uq_enrollments_campaign_person"),
    )

    # ---- convenience accessors used by templates, merge fields and exports
    @property
    def first_name(self):
        return self.person.first_name if self.person else None

    @property
    def last_name(self):
        return self.person.last_name if self.person else None

    @property
    def full_name(self):
        return self.person.full_name if self.person else ""

    @property
    def company(self):
        p = self.person
        return p.company.name if p and p.company else None

    @property
    def phone(self):
        return self.person.phone if self.person else None

    @property
    def tags(self):
        return self.person.tags if self.person else []

    @property
    def custom_fields(self):
        return dict(self.variables or {})

    @custom_fields.setter
    def custom_fields(self, value):
        value = {k: v for k, v in (value or {}).items() if k and v not in (None, "")}
        self.variables = value or None


class Message(Base):
    """The email for one enrollment at one stage: optional per-person overrides + delivery state."""
    __tablename__ = "messages"
    id = Column(Integer, primary_key=True)
    enrollment_id = Column(Integer, ForeignKey("enrollments.id", ondelete="CASCADE"), nullable=False, index=True)
    step_id = Column(Integer, ForeignKey("campaign_steps.id", ondelete="CASCADE"), nullable=False, index=True)
    position = Column(Integer, nullable=False)

    # per-person customisation (NULL/empty = use the campaign stage template)
    subject = Column(Text)
    body = Column(Text)
    due_at = Column(DateTime, nullable=True)            # override of the stage delay

    status = Column(String(20), default="pending", index=True)  # pending|sent|failed|skipped
    queued = Column(Boolean, default=False, index=True)         # send as soon as possible
    attempts = Column(Integer, default=0)
    last_error = Column(Text)
    next_attempt_at = Column(DateTime, nullable=True)
    sent_at = Column(DateTime, nullable=True)
    message_id = Column(String(300), index=True)        # RFC Message-ID (reply matching)
    # Sent from (on a pending email: the mailbox chosen for it). No index on purpose: released migration v0002 builds this table's model indexes.
    mailbox_id = Column(Integer, ForeignKey("mailboxes.id", ondelete="SET NULL"))
    sent_subject = Column(Text)                         # exact snapshot of what went out
    sent_body = Column(Text)
    open_token = Column(String(64), index=True)
    unsub_token = Column(String(64), index=True)

    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    enrollment = relationship("Enrollment", back_populates="messages")
    step = relationship("CampaignStep")
    mailbox = relationship("Mailbox")

    __table_args__ = (UniqueConstraint("enrollment_id", "step_id", name="uq_messages_enrollment_step"),)


class Event(Base):
    """Engagement log for campaign emails (sent, opened, clicked, replied, bounced, ...)."""
    __tablename__ = "events"
    id = Column(BigID, primary_key=True)
    enrollment_id = Column(Integer, ForeignKey("enrollments.id", ondelete="CASCADE"), nullable=False, index=True)
    stage = Column(Integer)
    type = Column(String(30), index=True)  # sent, failed, opened, clicked, replied, bounced, unsubscribed
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), default=utcnow, index=True)

    enrollment = relationship("Enrollment")

    __table_args__ = (Index("ix_events_enrollment_type", "enrollment_id", "type"),)


class ClickLink(Base):
    __tablename__ = "click_links"
    id = Column(BigID, primary_key=True)
    token = Column(String(64), unique=True, nullable=False)
    enrollment_id = Column(Integer, ForeignKey("enrollments.id", ondelete="CASCADE"), nullable=False, index=True)
    stage = Column(Integer)
    target_url = Column(Text, nullable=False)


class Suppression(Base):
    """Global do-not-contact list: exact addresses, whole domains or phone numbers."""
    __tablename__ = "suppressions"
    id = Column(Integer, primary_key=True)
    kind = Column(String(10), nullable=False)           # email | domain | phone
    value = Column(String(300), nullable=False, index=True)
    reason = Column(String(200))
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("kind", "value", name="uq_suppression"),)


class Template(Base):
    """Reusable message snippets that can be loaded into any campaign stage or inbox reply."""
    __tablename__ = "templates"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    channel = Column(String(20), nullable=False, default="email")
    subject = Column(Text)
    body = Column(Text)
    meta = Column(JSONDict)                             # e.g. WhatsApp template name / language
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


# ====================================================================== website checks

class SiteProfile(Base):
    """One row per company website: the latest result of each kind of check, for lists and ranking."""
    __tablename__ = "site_profiles"
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    url = Column(String(500))
    state = Column(String(20), nullable=False, default="pending")     # pending | ok | unknown | excluded
    note = Column(String(300))                                        # why it is unknown / excluded
    speed_mobile = Column(Integer)                                    # Google PageSpeed scores, 0-100
    speed_desktop = Column(Integer)
    seo = Column(Integer)
    technical = Column(Integer)
    security = Column(Integer)
    browser = Column(Integer)
    issue_count = Column(Integer, nullable=False, default=0)          # confirmed problems
    opportunity = Column(Integer, nullable=False, default=0)          # 0-100, who to contact first
    finding_codes = Column(JSONList, nullable=False, default=list)    # confirmed problem codes
    checked_at = Column(DateTime)
    share_token = Column(String(64), unique=True)                     # public report link, made on demand
    views = Column(Integer, nullable=False, default=0)                # opens of the public report
    last_viewed_at = Column(DateTime)
    created_at = _created()
    updated_at = _updated()

    company = relationship("Company")

    __table_args__ = (Index("ix_site_profiles_opportunity", "opportunity"),)


class SiteCheck(Base):
    """One run of one kind of check on a company website. Queued rows are the work queue."""
    __tablename__ = "site_checks"
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(20), nullable=False)                         # speed | seo | technical | security | browser
    status = Column(String(20), nullable=False, default="queued")     # queued | running | done | unknown | failed
    source = Column(String(20), nullable=False, default="auto")       # manual | auto | confirm
    url = Column(String(500), nullable=False)
    final_url = Column(String(500))
    score = Column(Integer)
    metrics = Column(JSONDict, nullable=False, default=dict)
    findings = Column(JSONList, nullable=False, default=list)         # [{code, confirmed, evidence, ...}]
    error = Column(String(500))
    not_before = Column(DateTime)                                     # confirmation runs wait until then
    requested_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    created_at = _created()
    started_at = Column(DateTime)
    finished_at = Column(DateTime)

    screenshots = relationship("SiteScreenshot", cascade="all, delete-orphan", passive_deletes=True,
                               order_by="SiteScreenshot.id")

    __table_args__ = (Index("ix_site_checks_queue", "status", "id"),
                      Index("ix_site_checks_company_kind", "company_id", "kind"))


class SiteScreenshot(Base):
    """A picture taken during a check; only the latest per company, kind and screen is kept."""
    __tablename__ = "site_screenshots"
    id = Column(Integer, primary_key=True)
    check_id = Column(Integer, ForeignKey("site_checks.id", ondelete="CASCADE"), nullable=False, index=True)
    screen = Column(String(20), nullable=False)                       # mobile | desktop
    content_type = Column(String(50), nullable=False)
    data = deferred(Column(LargeBinary, nullable=False))
    created_at = _created()
