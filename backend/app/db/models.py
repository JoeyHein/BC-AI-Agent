"""
Database Models for BC AI Agent
SQLAlchemy models for PostgreSQL database
"""

from datetime import datetime
from typing import Optional
from sqlalchemy import (
    Column, Integer, String, Text, DateTime, Date, Boolean, Float,
    ForeignKey, JSON, Enum as SQLEnum, ARRAY, Numeric, UniqueConstraint,
    Index, text, LargeBinary,
)
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.ext.mutable import MutableDict, MutableList
from sqlalchemy.orm import relationship
import enum

Base = declarative_base()


# Enums for memory system
class FeedbackType(enum.Enum):
    """Types of user feedback"""
    APPROVE = "approve"
    CORRECT = "correct"
    REJECT = "reject"


class KnowledgeType(enum.Enum):
    """Types of domain knowledge"""
    DOOR_MODEL = "door_model"
    CUSTOMER_PREFERENCE = "customer_preference"
    COMMON_PATTERN = "common_pattern"
    SPECIFICATION = "specification"
    PARSING_PATTERN = "parsing_pattern"


class UserRole(enum.Enum):
    """Staff role presets. Customer accounts stay on this column too.

    The names are what PostgreSQL stores (userrole). The values are what the
    API returns. Owner and admin can do everything; the other presets are
    starting points an owner can override per person. Reviewer is the old
    preset, kept so rows that have not been migrated still load.
    """
    OWNER = "owner"
    ADMIN = "admin"
    MANAGER = "manager"
    SALES = "sales"
    PURCHASING = "purchasing"
    WAREHOUSE = "warehouse"
    CONFIGURATOR = "configurator"
    REVIEWER = "reviewer"
    VIEWER = "viewer"


class UserType(enum.Enum):
    """User types - internal staff vs external customers"""
    INTERNAL = "internal"    # Internal staff users (admin app)
    CUSTOMER = "customer"    # External customer users (customer portal)


class AccountType(enum.Enum):
    """Account types for customer users"""
    DEALER = "dealer"              # Dealer / installer
    HOME_BUILDER = "home_builder"  # Home builder


class AccountStatus(enum.Enum):
    """Account approval status"""
    PENDING = "pending"
    ACTIVE = "active"
    DECLINED = "declined"


class User(Base):
    """Users - for authentication and permissions"""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    name = Column(String(255))
    role = Column(SQLEnum(UserRole), default=UserRole.VIEWER, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_login_at = Column(DateTime)

    # Customer portal fields
    # Using String instead of SQLEnum for SQLite compatibility
    # Valid values: 'INTERNAL', 'CUSTOMER' (matches UserType enum)
    user_type = Column(String(20), default='INTERNAL', nullable=True)
    bc_customer_id = Column(String(100), ForeignKey("bc_customers.bc_customer_id"), nullable=True)
    email_verified = Column(Boolean, default=False)  # For customer self-registration
    email_verification_token = Column(String(255), nullable=True)
    email_verification_expires = Column(DateTime, nullable=True)
    password_reset_token = Column(String(255), nullable=True)
    password_reset_expires = Column(DateTime, nullable=True)

    # Home builder / dealer account fields
    account_type = Column(String(20), default='dealer', nullable=True)  # 'dealer' or 'home_builder'
    account_status = Column(String(20), default='active', nullable=True)  # 'pending', 'active', 'declined'
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    company_name = Column(String(255), nullable=True)
    phone = Column(String(50), nullable=True)

    # Customer-side team admin. CUSTOMER users with this flag can add /
    # remove / disable other staff users sharing the same bc_customer_id.
    # OPENDC admins can override this from the admin portal.
    is_customer_admin = Column(Boolean, default=False, nullable=False)

    # Staff access. NULL means "use the preset for role". A dict is a
    # per-person override. Customer accounts leave this empty.
    permissions = Column(JSON, nullable=True)
    # True until the person opens the setup link and chooses a password.
    invite_pending = Column(Boolean, default=False, nullable=False)

    # Relationships
    email_connections = relationship("EmailConnection", back_populates="user", cascade="all, delete-orphan")
    bc_customer = relationship("BCCustomer", foreign_keys=[bc_customer_id], primaryjoin="User.bc_customer_id == BCCustomer.bc_customer_id")
    saved_quote_configs = relationship(
        "SavedQuoteConfig",
        foreign_keys="SavedQuoteConfig.user_id",
        back_populates="user",
        cascade="all, delete-orphan",
    )
    projects = relationship("Project", back_populates="customer", cascade="all, delete-orphan")
    install_referrals = relationship("InstallReferral", back_populates="customer", cascade="all, delete-orphan")
    install_handoffs = relationship("InstallHandoff", back_populates="customer", cascade="all, delete-orphan")
    approver = relationship("User", remote_side=[id], foreign_keys=[approved_by])

    def __repr__(self):
        role = self.role.value if self.role is not None else None
        return f"<User(id={self.id}, email={self.email}, role={role}, type={self.user_type})>"


class StaffAccessAudit(Base):
    """Who changed a staff login, and what changed. No passwords or tokens."""
    __tablename__ = "staff_access_audit"

    id = Column(Integer, primary_key=True, index=True)
    actor_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor_email = Column(String(255), nullable=True)
    target_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    target_email = Column(String(255), nullable=True)
    action = Column(String(40), nullable=False)
    detail = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<StaffAccessAudit(id={self.id}, action={self.action}, target={self.target_email})>"


class EmailConnection(Base):
    """Email connections - stores OAuth tokens for connected email accounts"""
    __tablename__ = "email_connections"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    email_address = Column(String(255), unique=True, nullable=False, index=True)

    # OAuth tokens
    access_token = Column(Text, nullable=False)
    refresh_token = Column(Text)
    token_expires_at = Column(DateTime)

    # Status
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_checked_at = Column(DateTime)
    last_sync_status = Column(String(50))  # success, error, auth_failed

    # Relationships
    user = relationship("User", back_populates="email_connections")

    def __repr__(self):
        return f"<EmailConnection(id={self.id}, email={self.email_address}, active={self.is_active})>"


class EmailLog(Base):
    """Email logs - stores all incoming emails"""
    __tablename__ = "email_logs"

    id = Column(Integer, primary_key=True, index=True)
    message_id = Column(String(255), unique=True, nullable=False, index=True)
    received_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    from_address = Column(String(255), nullable=False)
    subject = Column(Text)
    body = Column(Text)
    attachments = Column(JSON)  # JSONB in PostgreSQL
    # What shadow mode would have done. Kept off the attachment list, which
    # is the customer's files.
    inbox_shadow = Column(JSON)
    parsed_at = Column(DateTime)
    status = Column(String(50), default="pending")  # pending, parsed, quote_created, error

    # AI Categorization Learning System
    ai_category = Column(String(50))  # quote_request, quote_modification, invoice, inquiry, other, etc.
    ai_category_confidence = Column(Float)  # 0.0-1.0
    ai_category_reasoning = Column(Text)  # Why AI chose this category
    user_verified_category = Column(String(50))  # User's correction (if different from AI)
    categorization_correct = Column(Boolean)  # Was AI categorization correct?

    # Quote Modification Detection
    is_modification = Column(Boolean, default=False)  # Detected as modifying existing quote
    referenced_quote_number = Column(String(100))  # Quote number mentioned in email
    modification_type = Column(String(50))  # dimension_change, color_change, etc.

    # Relationship
    quote_requests = relationship("QuoteRequest", back_populates="email")

    def __repr__(self):
        return f"<EmailLog(id={self.id}, from={self.from_address}, status={self.status})>"


class QuoteRequest(Base):
    """Quote requests - parsed from emails"""
    __tablename__ = "quote_requests"

    id = Column(Integer, primary_key=True, index=True)
    email_id = Column(Integer, ForeignKey("email_logs.id"), nullable=False)
    customer_name = Column(String(255))
    contact_email = Column(String(255))
    contact_phone = Column(String(50))
    door_specs = Column(JSON)  # {type, quantity, size, color, style, etc.}
    parsed_data = Column(JSON)  # raw AI extraction
    confidence_scores = Column(JSON)  # per-field confidence
    bc_quote_id = Column(String(50))  # BC quote number
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    status = Column(String(50), default="pending")  # pending, approved, rejected, created

    # Quote Modification Tracking
    is_modification = Column(Boolean, default=False)  # True if this modifies an existing quote
    parent_quote_id = Column(Integer, ForeignKey("quote_requests.id"), nullable=True)  # Original quote being modified
    revision_number = Column(Integer, default=1)  # 1 = original, 2+ = revisions
    modification_type = Column(String(50))  # dimension_change, color_change, quantity_change, spec_change, cancellation
    modification_notes = Column(Text)  # AI-detected changes summary

    # How each quoted field was chosen, and where the quote stepped off
    # what the email or the customer profile said. Shape is owned by
    # customer_profile_service. Staff review reads these directly.
    field_sources = Column(JSON)  # {deliveryType, doors: [{trackMount: {value, source, ...}}]}
    deviations = Column(JSON)  # [{kind, field, reason, ...}]
    matched_bc_customer_id = Column(String(100), index=True)
    customer_match = Column(JSON)  # {method, confident, reason, bc_customer_id}

    # Relationships
    email = relationship("EmailLog", back_populates="quote_requests")
    parent_quote = relationship("QuoteRequest", remote_side=[id], backref="revisions")
    ai_decisions = relationship("AIDecision", back_populates="quote_request")
    user_feedback = relationship("UserFeedback", back_populates="quote_request")
    quote_items = relationship("QuoteItem", back_populates="quote_request", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<QuoteRequest(id={self.id}, customer={self.customer_name}, status={self.status})>"


class CustomerOrderApproval(Base):
    """A customer's go-ahead, waiting for staff to convert one SQ to a sales order.

    ready has one matched quote. needs_choice means staff pick the SQ.
    Nothing here is converted until that click.
    """
    __tablename__ = "customer_order_approvals"

    id = Column(Integer, primary_key=True, index=True)
    email_log_id = Column(Integer, ForeignKey("email_logs.id"), nullable=True, index=True)
    status = Column(String(30), nullable=False, default="needs_choice", index=True)
    match_method = Column(String(40))
    bc_quote_number = Column(String(50))
    quote_request_id = Column(Integer, ForeignKey("quote_requests.id"), nullable=True, index=True)
    candidates = Column(JSON)
    customer_po = Column(String(80))
    po_source = Column(String(120))
    excerpt = Column(Text)
    from_address = Column(String(255))
    subject = Column(Text)
    graph_message_id = Column(String(500))
    mailbox = Column(String(255))
    bc_order_number = Column(String(50))
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    decided_at = Column(DateTime)
    decided_by = Column(String(255))

    def __repr__(self):
        return f"<CustomerOrderApproval(id={self.id}, status={self.status}, sq={self.bc_quote_number})>"


class QuotePoIntake(Base):
    """A customer purchase-order email and what we did with the matching quote.

    off stores nothing. shadow stores the decision and does not call
    Business Central. on converts only a high-confidence match, through
    OrderLifecycleService.convert_quote_to_order. Anything unsure stays
    here for staff. ``overdue`` is the safety net: the email is more than
    four business hours old and still has no sales order.
    """

    __tablename__ = "quote_po_intakes"

    id = Column(Integer, primary_key=True, index=True)
    graph_message_id = Column(String(500), nullable=True, unique=True, index=True)
    email_log_id = Column(Integer, ForeignKey("email_logs.id"), nullable=True, index=True)
    mailbox = Column(String(255))
    from_address = Column(String(255))
    subject = Column(Text)
    received_at = Column(DateTime, nullable=True, index=True)
    customer_po = Column(String(80))
    po_source = Column(String(120))
    referenced_quotes = Column(JSON)
    amount_cents = Column(Integer, nullable=True)
    line_hints = Column(JSON)
    excerpt = Column(Text)
    attachment_names = Column(JSON)
    status = Column(String(30), nullable=False, default="review", index=True)
    review_reason = Column(String(40))
    confidence = Column(String(20))
    match_method = Column(String(40))
    bc_quote_number = Column(String(50))
    quote_request_id = Column(Integer, ForeignKey("quote_requests.id"), nullable=True, index=True)
    candidates = Column(JSON)
    bc_order_number = Column(String(50))
    bc_order_id = Column(String(100))
    planned_action = Column(Text)
    overdue = Column(Boolean, nullable=False, default=False, index=True)
    decided_at = Column(DateTime)
    decided_by = Column(String(255))
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        Index(
            "uq_quote_po_intakes_active_sq",
            "bc_quote_number",
            unique=True,
            sqlite_where=text("status IN ('converting', 'converted')"),
            postgresql_where=text("status IN ('converting', 'converted')"),
        ),
    )

    def __repr__(self):
        return f"<QuotePoIntake(id={self.id}, status={self.status}, sq={self.bc_quote_number})>"


class AIDecision(Base):
    """AI decisions - audit trail for all AI actions"""
    __tablename__ = "ai_decisions"

    id = Column(Integer, primary_key=True, index=True)
    quote_request_id = Column(Integer, ForeignKey("quote_requests.id"))
    decision_type = Column(String(100), nullable=False)  # email_parse, pricing_calc, etc.
    input_data = Column(JSON)
    output_data = Column(JSON)
    confidence_score = Column(Float)
    model_used = Column(String(100))  # Anthropic model id, from ANTHROPIC_MODEL
    prompt_tokens = Column(Integer)
    completion_tokens = Column(Integer)
    human_override = Column(Boolean, default=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    # Relationship
    quote_request = relationship("QuoteRequest", back_populates="ai_decisions")

    def __repr__(self):
        return f"<AIDecision(id={self.id}, type={self.decision_type}, confidence={self.confidence_score})>"


class VendorPerformance(Base):
    """Vendor performance - intelligence engine for PO automation"""
    __tablename__ = "vendor_performance"

    id = Column(Integer, primary_key=True, index=True)
    vendor_id = Column(String(50), nullable=False, index=True)  # BC vendor ID
    vendor_name = Column(String(255), nullable=False)
    item_id = Column(String(50), index=True)  # BC item ID
    total_orders = Column(Integer, default=0)
    on_time_deliveries = Column(Integer, default=0)
    average_lead_time_days = Column(Float)
    reliability_score = Column(Float)  # 0-1
    last_order_date = Column(DateTime)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<VendorPerformance(vendor={self.vendor_name}, score={self.reliability_score})>"


class AuditTrail(Base):
    """Audit trail - track all user and system actions"""
    __tablename__ = "audit_trail"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(String(50))  # Azure AD user ID
    action = Column(String(100), nullable=False)  # quote_created, quote_approved, etc.
    entity_type = Column(String(50))  # quote, sales_order, po
    entity_id = Column(String(50))  # BC entity ID
    details = Column(JSON)
    timestamp = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    def __repr__(self):
        return f"<AuditTrail(id={self.id}, action={self.action}, entity={self.entity_type})>"


class UserFeedback(Base):
    """User feedback - for AI training and improvement (legacy field-level)"""
    __tablename__ = "user_feedback"

    id = Column(Integer, primary_key=True, index=True)
    quote_request_id = Column(Integer, ForeignKey("quote_requests.id"), nullable=False)
    field_name = Column(String(100))  # which field was corrected
    ai_value = Column(Text)
    correct_value = Column(Text)
    feedback_by = Column(String(50))  # user ID
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    # Relationship
    quote_request = relationship("QuoteRequest", back_populates="user_feedback")

    def __repr__(self):
        return f"<UserFeedback(id={self.id}, field={self.field_name}, by={self.feedback_by})>"


# ============================================================================
# MEMORY & LEARNING SYSTEM MODELS
# ============================================================================

class ParseFeedback(Base):
    """Comprehensive feedback on AI parses - enables learning from corrections"""
    __tablename__ = "parse_feedback"

    id = Column(Integer, primary_key=True, index=True)
    quote_request_id = Column(Integer, ForeignKey("quote_requests.id"), nullable=False, index=True)
    user_id = Column(String(50), nullable=False)  # Azure AD user ID
    feedback_type = Column(SQLEnum(FeedbackType), nullable=False, index=True)

    # Store both versions for comparison
    original_parse = Column(JSON)  # What AI originally extracted
    corrected_parse = Column(JSON)  # User's corrections (null if approved/rejected)

    feedback_notes = Column(Text)  # User's explanation
    review_time_seconds = Column(Integer)  # How long user spent reviewing
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    # Relationship
    quote_request = relationship("QuoteRequest", foreign_keys=[quote_request_id])

    def __repr__(self):
        return f"<ParseFeedback(id={self.id}, type={self.feedback_type.value}, quote={self.quote_request_id})>"


class DomainKnowledge(Base):
    """Learned patterns and domain-specific knowledge"""
    __tablename__ = "domain_knowledge"

    id = Column(Integer, primary_key=True, index=True)
    knowledge_type = Column(SQLEnum(KnowledgeType), nullable=False, index=True)
    entity = Column(String(255), nullable=False, index=True)  # e.g., "TX450", "ABC Company"

    # Flexible JSON storage for different knowledge types
    pattern_data = Column(JSON, nullable=False)
    # Examples:
    # door_model: {"common_widths": [8,9,10], "default_track": "2\"", ...}
    # customer_preference: {"typical_quantity": 5, "preferred_colors": ["Brown"], ...}
    # common_pattern: {"when": "subject contains 'urgent'", "then": "set priority high"}

    confidence = Column(Float, default=0.5)  # How confident we are in this knowledge (0-1)
    usage_count = Column(Integer, default=0)  # How many times successfully used
    success_rate = Column(Float, default=0.0)  # % of times this knowledge helped

    source = Column(String(100))  # "user_feedback", "auto_extracted", "manual_entry"
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow, index=True)

    def __repr__(self):
        return f"<DomainKnowledge(type={self.knowledge_type.value}, entity={self.entity}, conf={self.confidence:.2f})>"


class ParseExample(Base):
    """High-quality parse examples for RAG (Retrieval-Augmented Generation)"""
    __tablename__ = "parse_examples"

    id = Column(Integer, primary_key=True, index=True)
    quote_request_id = Column(Integer, ForeignKey("quote_requests.id"), nullable=False, unique=True)

    # The example data
    email_subject = Column(Text)
    email_body = Column(Text)
    parsed_result = Column(JSON, nullable=False)

    # Quality indicators
    is_verified = Column(Boolean, default=False, index=True)  # User approved this parse
    quality_score = Column(Float, default=0.5, index=True)  # Overall quality (0-1)
    completeness_score = Column(Float)  # % of fields filled

    # For retrieval/matching
    tags = Column(ARRAY(String), default=list)  # ["TX450", "multi-door", "complete-specs", "urgent"]
    door_models = Column(ARRAY(String), default=list)  # Extracted door models for quick filtering
    customer_name = Column(String(255), index=True)

    # Usage tracking
    times_retrieved = Column(Integer, default=0)  # How often used as an example
    times_helpful = Column(Integer, default=0)  # How often it led to good parse

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    last_used_at = Column(DateTime)

    # Relationship
    quote_request = relationship("QuoteRequest", foreign_keys=[quote_request_id])

    def __repr__(self):
        return f"<ParseExample(id={self.id}, quality={self.quality_score:.2f}, verified={self.is_verified})>"


class LearningMetrics(Base):
    """Track learning progress and system improvement over time"""
    __tablename__ = "learning_metrics"

    id = Column(Integer, primary_key=True, index=True)
    metric_date = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    # Parse accuracy metrics
    total_parses = Column(Integer, default=0)
    approved_parses = Column(Integer, default=0)
    corrected_parses = Column(Integer, default=0)
    rejected_parses = Column(Integer, default=0)
    approval_rate = Column(Float)  # approved / total

    # Confidence metrics
    avg_confidence = Column(Float)
    avg_confidence_approved = Column(Float)  # Confidence of approved parses
    avg_confidence_rejected = Column(Float)  # Confidence of rejected parses

    # Knowledge base growth
    total_examples = Column(Integer, default=0)
    verified_examples = Column(Integer, default=0)
    total_knowledge_items = Column(Integer, default=0)

    # Performance
    avg_parse_time_ms = Column(Float)
    avg_retrieval_time_ms = Column(Float)

    # Model info
    model_used = Column(String(100))

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<LearningMetrics(date={self.metric_date.date()}, approval_rate={self.approval_rate:.2%})>"


# ============================================================================
# QUOTE GENERATION MODELS (Week 3)
# ============================================================================

class QuoteItem(Base):
    """Individual line items for quote generation"""
    __tablename__ = "quote_items"

    id = Column(Integer, primary_key=True, index=True)
    quote_request_id = Column(Integer, ForeignKey("quote_requests.id", ondelete="CASCADE"), nullable=False, index=True)

    # Item details
    item_type = Column(String(50), nullable=False, index=True)  # 'door', 'hardware', 'glazing', 'installation'
    product_code = Column(String(100))  # BC product code
    description = Column(Text)

    # Pricing
    quantity = Column(Integer, nullable=False)
    unit_price = Column(Numeric(10, 2))
    total_price = Column(Numeric(10, 2))

    # Additional data
    item_metadata = Column(JSON)  # Additional item details (specs, options, etc.)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    # Relationships
    quote_request = relationship("QuoteRequest", back_populates="quote_items")

    def __repr__(self):
        return f"<QuoteItem(id={self.id}, type={self.item_type}, qty={self.quantity}, price={self.total_price})>"


class PricingRule(Base):
    """Business rules for quote pricing calculations"""
    __tablename__ = "pricing_rules"

    id = Column(Integer, primary_key=True, index=True)

    # Rule identification
    rule_type = Column(String(50), nullable=False, index=True)  # 'base_price', 'volume_discount', 'shipping', etc.
    entity = Column(String(100), index=True)  # 'TX450', 'AL976', 'customer:ABC', 'glazing:thermopane', etc.

    # Rule logic
    condition = Column(JSON)  # { "min_qty": 5, "max_qty": 10, "customer_tier": "preferred" }
    action = Column(JSON, nullable=False)  # { "discount_percent": 10 } or { "price": 1200 }

    # Rule metadata
    priority = Column(Integer, nullable=False, default=0, index=True)  # Higher priority rules apply first
    is_active = Column(Boolean, nullable=False, default=True, index=True)
    description = Column(Text)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<PricingRule(id={self.id}, type={self.rule_type}, entity={self.entity}, active={self.is_active})>"

    def matches(self, context: dict) -> bool:
        """Check if this rule's conditions match the given context"""
        if not self.is_active:
            return False

        if not self.condition:
            return True  # No conditions means always match

        # Check each condition
        for key, value in self.condition.items():
            context_value = context.get(key)

            # Range conditions (min_qty, max_qty, etc.)
            if key.startswith("min_"):
                if context_value is None or context_value < value:
                    return False
            elif key.startswith("max_"):
                if context_value is None or context_value > value:
                    return False
            # Exact match conditions
            elif context_value != value:
                return False

        return True

    def apply(self, base_value: float) -> float:
        """Apply this rule's action to a base value"""
        if "discount_percent" in self.action:
            return base_value * (1 - self.action["discount_percent"] / 100)
        elif "discount_amount" in self.action:
            return base_value - self.action["discount_amount"]
        elif "price" in self.action:
            return self.action["price"]
        elif "multiplier" in self.action:
            return base_value * self.action["multiplier"]

        return base_value


class BCCustomer(Base):
    """Cached Business Central customer data"""
    __tablename__ = "bc_customers"

    id = Column(Integer, primary_key=True, index=True)

    # BC identification
    bc_customer_id = Column(String(100), unique=True, nullable=False, index=True)

    # Customer details
    company_name = Column(String(255), index=True)
    contact_name = Column(String(255))
    email = Column(String(255), index=True)
    phone = Column(String(50))
    address = Column(JSON)  # { "street": "...", "city": "...", "province": "...", "postal": "..." }

    # Pricing and classification
    pricing_tier = Column(String(50))  # portal tier: gold, silver, bronze, retail
    price_multiplier = Column(Float, nullable=True)  # BC price multiplier % (e.g. +10 = 10% markup, -5 = 5% discount)
    bc_price_group = Column(String(100), nullable=True)  # BC customerPriceGroup code (e.g. RETAIL, CONTRACTOR)
    # Portal freight rule for this customer. Null and "default" use the
    # province rate (Alberta 7%, everyone else 9%). "waive" is freight $0.
    # "percent" uses freight_percent instead of the province rate.
    # A null value can still receive a one-time seed (Marquis / MRQ).
    # An explicit "default" is an admin choice and is not re-seeded.
    freight_override = Column(String(20), nullable=True)
    freight_percent = Column(Float, nullable=True)
    customer_metadata = Column(JSON)  # Additional BC customer data
    # Human BC customer number (C00123). Portal users store the GUID in
    # users.bc_customer_id; order_board_orders.customer_number is this value.
    customer_number = Column(String(40), nullable=True, index=True)

    # Sync tracking
    last_synced = Column(DateTime)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    # CRM interaction history — call transcripts, email threads, meeting notes.
    notes = relationship("CustomerNote", back_populates="customer", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<BCCustomer(id={self.bc_customer_id}, name={self.company_name})>"


class CustomerProfile(Base):
    """Ordering profile for one BC customer.

    Keyed by the same bc_customer_id the rest of the portal uses for
    pricing (the BC customer GUID, or a number when that is what BC
    stored). Inferred values live in ``fields`` with evidence and
    confidence. A staff edit sets ``locked`` on that field; a locked
    value is not replaced by the history seed and beats an email that
    left the field blank.
    """
    __tablename__ = "customer_profiles"

    id = Column(Integer, primary_key=True, index=True)
    bc_customer_id = Column(String(100), unique=True, nullable=False, index=True)
    # Human BC customer number (C00123) when we know it. The row is still
    # keyed by bc_customer_id so quoting can join it to price lists.
    customer_number = Column(String(50), index=True)

    # field key -> {value, locked, confidence, support, total, evidence, counts, source, locked_by, locked_at}
    fields = Column(JSON, nullable=False, default=dict)
    # [{name, email, role}] role is "quote" or "po"
    contacts = Column(JSON, nullable=False, default=list)
    # ["gnb.example"] — used for domain matching. Free-mail domains are not stored.
    email_domains = Column(JSON, nullable=False, default=list)
    # {value: {name, address, city, state, postal}, locked, evidence, source}
    ship_to = Column(JSON, nullable=True)

    contacts_locked = Column(Boolean, nullable=False, default=False)
    domains_locked = Column(Boolean, nullable=False, default=False)
    ship_to_locked = Column(Boolean, nullable=False, default=False)

    documents_seen = Column(Integer, nullable=False, default=0)
    last_seeded_at = Column(DateTime)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<CustomerProfile(bc_customer_id={self.bc_customer_id})>"


class CustomerNote(Base):
    """CRM note — call transcript, email log, meeting notes. Written by Donna
    and other AI agents when they interact with a customer on the user's behalf.

    Matching is by normalized phone number. If no BCCustomer matches, the note
    is stored with bc_customer_id=NULL in an "unmatched" bucket for later
    triage. Once a customer is identified, the link can be set manually.
    """
    __tablename__ = "customer_notes"

    id = Column(Integer, primary_key=True, index=True)

    # Link to customer (nullable — unmatched notes live here until linked)
    bc_customer_id = Column(String(100), ForeignKey("bc_customers.bc_customer_id"), nullable=True, index=True)

    # The phone number / email we used to try to match — always stored even if unmatched
    match_key = Column(String(255), nullable=True, index=True)
    match_key_type = Column(String(20), nullable=False, default="phone")  # phone | email

    # Note content
    note_type = Column(String(20), nullable=False, index=True)  # call | email | meeting | sms
    subject = Column(String(255))  # short headline for list view
    body = Column(Text, nullable=False)  # full transcript, summary, or message body

    # Provenance — who wrote this note
    source = Column(String(50), nullable=False, default="donna_pa")  # donna_pa | manual | email_agent
    source_ref = Column(String(255), nullable=True)  # external id (phone call id, email message id)

    # Structured extras (duration, caller name, action outcomes, etc.)
    note_metadata = Column(JSON, nullable=True)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    customer = relationship("BCCustomer", back_populates="notes")

    def __repr__(self):
        return f"<CustomerNote(id={self.id}, type={self.note_type}, customer={self.bc_customer_id or 'unmatched'})>"


# ============================================================================
# ORDER LIFECYCLE MODELS (Order-to-Cash Automation)
# ============================================================================

class OrderStatus(enum.Enum):
    """Sales order status states"""
    PENDING = "pending"           # Awaiting conversion from quote
    CONFIRMED = "confirmed"       # Order confirmed, awaiting production
    IN_PRODUCTION = "in_production"  # Production orders created
    READY_TO_SHIP = "ready_to_ship"  # Production complete
    SHIPPED = "shipped"           # Shipped to customer
    INVOICED = "invoiced"         # Invoice generated
    COMPLETED = "completed"       # Fully paid and closed
    CANCELLED = "cancelled"


class ProductionStatus(enum.Enum):
    """Production order status states"""
    PLANNED = "planned"           # Production order planned
    RELEASED = "released"         # Released for production
    IN_PROGRESS = "in_progress"   # Currently being manufactured
    FINISHED = "finished"         # Production complete
    CANCELLED = "cancelled"


class InvoiceStatus(enum.Enum):
    """Invoice status states"""
    DRAFT = "draft"               # Draft invoice not yet posted
    POSTED = "posted"             # Posted to general ledger
    PAID = "paid"                 # Payment received
    PARTIALLY_PAID = "partially_paid"
    OVERDUE = "overdue"
    CANCELLED = "cancelled"


class SalesOrder(Base):
    """Sales orders - converted from quotes, tracked through fulfillment"""
    __tablename__ = "sales_orders"

    id = Column(Integer, primary_key=True, index=True)
    quote_request_id = Column(Integer, ForeignKey("quote_requests.id"), index=True)

    # BC Integration
    bc_id = Column(String(100), index=True)  # BC order GUID (id field from API)
    bc_order_id = Column(String(100), unique=True, index=True)  # Legacy - BC sales order GUID
    bc_order_number = Column(String(50), index=True)  # e.g., "SO-001234"
    bc_quote_number = Column(String(50))  # Source quote reference

    # Customer
    customer_id = Column(String(100))  # BC customer ID (legacy)
    bc_customer_id = Column(String(100), index=True)  # BC customer GUID
    customer_number = Column(String(50))  # BC customer number (e.g., "C00123")
    customer_name = Column(String(255))
    customer_email = Column(String(255))

    # Order details
    status = Column(
        SQLEnum(OrderStatus, values_callable=lambda x: [e.value for e in x]),
        default=OrderStatus.PENDING,
        index=True,
    )
    total_amount = Column(Numeric(12, 2))
    currency = Column(String(10), default="CAD")

    # Dates
    order_date = Column(DateTime)  # BC order date
    requested_delivery_date = Column(DateTime)  # Requested delivery
    scheduled_date = Column(DateTime, index=True)  # Production/picking scheduled date

    # Addresses
    shipping_address = Column(Text)  # Full shipping address
    billing_address = Column(Text)  # Full billing address

    # External reference for tracking
    external_document_number = Column(String(100))  # AI-QR-xxx for AI-generated orders

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    confirmed_at = Column(DateTime)
    production_started_at = Column(DateTime)
    production_completed_at = Column(DateTime)
    shipped_at = Column(DateTime)
    invoiced_at = Column(DateTime)
    completed_at = Column(DateTime)

    # Sync tracking
    last_synced_at = Column(DateTime)
    bc_last_modified = Column(DateTime)

    # Relationships
    quote_request = relationship("QuoteRequest", foreign_keys=[quote_request_id])
    line_items = relationship("SalesOrderLineItem", back_populates="sales_order", cascade="all, delete-orphan")
    production_orders = relationship("ProductionOrder", back_populates="sales_order", cascade="all, delete-orphan")
    shipments = relationship("Shipment", back_populates="sales_order", cascade="all, delete-orphan")
    invoices = relationship("Invoice", back_populates="sales_order", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<SalesOrder(id={self.id}, bc_number={self.bc_order_number}, status={self.status.value})>"


class OrderViewState(Base):
    """Per-order view tracking for the admin Order Management page.

    Marks which BC sales orders have been opened/acknowledged by a sales
    agent. Orders without a row here render with a NEW badge so unattended
    orders are visible at a glance. Source of truth is local — BC is not
    written to.
    """
    __tablename__ = "order_view_state"

    bc_order_number = Column(String(50), primary_key=True)
    viewed_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    viewed_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)

    viewed_by = relationship("User", lazy="joined")

    def __repr__(self):
        return f"<OrderViewState(bc_order_number={self.bc_order_number}, viewed_at={self.viewed_at})>"


class SalesOrderLineItem(Base):
    """Line items within a sales order - synced from BC"""
    __tablename__ = "sales_order_line_items"

    id = Column(Integer, primary_key=True, index=True)
    sales_order_id = Column(Integer, ForeignKey("sales_orders.id"), nullable=False, index=True)

    # BC Integration
    bc_line_no = Column(Integer, nullable=False)  # BC line number (10000, 20000, etc.)
    bc_document_no = Column(String(50), index=True)  # BC sales order number

    # Line item details
    item_no = Column(String(100), index=True)  # BC item number
    description = Column(Text)
    quantity = Column(Float, default=1)
    unit_of_measure = Column(String(20))
    unit_price = Column(Numeric(12, 2))
    line_amount = Column(Numeric(12, 2))

    # Type indicator
    line_type = Column(String(20))  # 'Item', 'Resource', 'G/L Account', etc.

    # Pick/Pack tracking (for orders without production orders)
    quantity_picked = Column(Float, default=0)  # How many have been picked
    picked_at = Column(DateTime)  # When the pick was confirmed
    picked_by = Column(String(100))  # User who confirmed the pick

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_synced_at = Column(DateTime)

    # Relationships
    sales_order = relationship("SalesOrder", back_populates="line_items")
    production_orders = relationship("ProductionOrder", back_populates="line_item")

    def __repr__(self):
        return f"<SalesOrderLineItem(id={self.id}, item_no={self.item_no}, qty={self.quantity})>"

    def to_dict(self):
        return {
            "id": self.id,
            "salesOrderId": self.sales_order_id,
            "bcLineNo": self.bc_line_no,
            "bcDocumentNo": self.bc_document_no,
            "itemNo": self.item_no,
            "description": self.description,
            "quantity": self.quantity,
            "unitOfMeasure": self.unit_of_measure,
            "unitPrice": float(self.unit_price) if self.unit_price else None,
            "lineAmount": float(self.line_amount) if self.line_amount else None,
            "lineType": self.line_type,
            "quantityPicked": self.quantity_picked or 0,
            "pickedAt": self.picked_at.isoformat() if self.picked_at else None,
            "pickedBy": self.picked_by,
            "isPicked": self.quantity_picked is not None and self.quantity_picked >= (self.quantity or 0),
        }


class ProductionOrder(Base):
    """Production orders - created from sales order line items"""
    __tablename__ = "production_orders"

    id = Column(Integer, primary_key=True, index=True)
    sales_order_id = Column(Integer, ForeignKey("sales_orders.id"), nullable=True, index=True)  # Nullable for orphan BC orders
    line_item_id = Column(Integer, ForeignKey("sales_order_line_items.id"), nullable=True, index=True)  # Link to source line item

    # BC Integration
    bc_prod_order_id = Column(String(100), unique=True, index=True)
    bc_prod_order_number = Column(String(50), index=True)  # e.g., "PO-001234"

    # Production details
    status = Column(
        SQLEnum(ProductionStatus, values_callable=lambda x: [e.value for e in x]),
        default=ProductionStatus.PLANNED,
        index=True,
    )
    item_type = Column(String(50), index=True)  # 'door', 'spring', 'hardware', etc.
    item_code = Column(String(100))  # BC item/product code
    item_description = Column(Text)
    quantity = Column(Integer, nullable=False)
    quantity_completed = Column(Integer, default=0)

    # Specifications (JSON for flexible storage of item-specific details)
    # For springs: {wire_diameter, coil_diameter, length, ippt, mip_per_spring, turns, cycle_life, drum_model, door_weight}
    # For doors: {model, size, color, panel_config}
    specifications = Column(JSON)

    # Inventory allocation
    inventory_allocated = Column(Boolean, default=False)
    inventory_allocation_id = Column(String(100))  # BC inventory allocation reference
    stock_available = Column(Integer)  # Available stock at time of creation
    stock_reserved = Column(Integer, default=0)  # Reserved for this production order

    # Scheduling
    due_date = Column(DateTime)
    start_date = Column(DateTime)
    end_date = Column(DateTime)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    started_at = Column(DateTime)
    finished_at = Column(DateTime)

    # Sync tracking
    last_synced_at = Column(DateTime)

    # Relationships
    sales_order = relationship("SalesOrder", back_populates="production_orders")
    line_item = relationship("SalesOrderLineItem", back_populates="production_orders")

    def __repr__(self):
        return f"<ProductionOrder(id={self.id}, bc_number={self.bc_prod_order_number}, status={self.status.value})>"


class Shipment(Base):
    """Shipments - tracks shipping of sales orders"""
    __tablename__ = "shipments"

    id = Column(Integer, primary_key=True, index=True)
    sales_order_id = Column(Integer, ForeignKey("sales_orders.id"), nullable=False, index=True)

    # BC Integration
    bc_shipment_id = Column(String(100), unique=True, index=True)
    shipment_number = Column(String(50), index=True)  # e.g., "SS-001234"

    # Shipment details
    shipped_date = Column(DateTime)
    tracking_number = Column(String(100))
    carrier = Column(String(100))  # e.g., "FedEx", "UPS", "Local Delivery"
    shipping_method = Column(String(100))

    # Destination
    ship_to_name = Column(String(255))
    ship_to_address = Column(JSON)  # Full address details

    # Quantities
    total_packages = Column(Integer)
    total_weight = Column(Numeric(10, 2))
    weight_unit = Column(String(10), default="kg")

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    delivered_at = Column(DateTime)

    # Sync tracking
    last_synced_at = Column(DateTime)

    # Relationships
    sales_order = relationship("SalesOrder", back_populates="shipments")

    def __repr__(self):
        return f"<Shipment(id={self.id}, number={self.shipment_number}, tracking={self.tracking_number})>"


class Invoice(Base):
    """Invoices - generated from shipped orders"""
    __tablename__ = "invoices"

    id = Column(Integer, primary_key=True, index=True)
    sales_order_id = Column(Integer, ForeignKey("sales_orders.id"), nullable=False, index=True)

    # BC Integration
    bc_invoice_id = Column(String(100), unique=True, index=True)
    invoice_number = Column(String(50), index=True)  # e.g., "SI-001234"

    # Invoice details
    status = Column(
        SQLEnum(InvoiceStatus, values_callable=lambda x: [e.value for e in x]),
        default=InvoiceStatus.DRAFT,
        index=True,
    )
    total_amount = Column(Numeric(12, 2))
    tax_amount = Column(Numeric(10, 2))
    currency = Column(String(10), default="CAD")

    # Payment terms
    due_date = Column(DateTime)
    payment_terms = Column(String(50))  # e.g., "Net 30"

    # Payment tracking
    amount_paid = Column(Numeric(12, 2), default=0)
    amount_remaining = Column(Numeric(12, 2))

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    posted_at = Column(DateTime)
    paid_at = Column(DateTime)

    # Sync tracking
    last_synced_at = Column(DateTime)

    # Relationships
    sales_order = relationship("SalesOrder", back_populates="invoices")

    def __repr__(self):
        return f"<Invoice(id={self.id}, number={self.invoice_number}, status={self.status.value}, amount={self.total_amount})>"


# ============================================================================
# CUSTOMER PORTAL MODELS
# ============================================================================

class SavedQuoteConfig(Base):
    """Saved door configurations - customer drafts for quote building"""
    __tablename__ = "saved_quote_configs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)

    # Configuration details
    name = Column(String(255))  # Customer-assigned name for this config
    description = Column(Text)  # Optional notes/description
    # MutableDict so SQLAlchemy detects in-place mutations (line_map updates,
    # door edits) and persists them on commit. Without this, dict edits that
    # don't change the column reference are silently dropped.
    config_data = Column(MutableDict.as_mutable(JSON), nullable=False)

    # Status tracking
    is_submitted = Column(Boolean, default=False, index=True)
    bc_quote_number = Column(String(50), nullable=True)  # BC quote number if submitted
    bc_quote_id = Column(String(100), nullable=True)  # BC quote GUID if submitted

    # Per-door + shared BC line ID map. Shape:
    #   {"doors": {"1": ["line-id-1", ...], "2": [...]},
    #    "shared": {"freight": [...], "install": [...], "volume_discount": [...]}}
    # Used to surgically delete/replace only the lines for changed doors on edit,
    # keeping the BC quote number stable.
    bc_line_map = Column(MutableDict.as_mutable(JSON), nullable=True)

    # Staff-only price and freight overrides. Customer save/update payloads
    # cannot write this column. Shape:
    #   {"linePriceOverrides": [{"partNumber", "unitPrice", "doorIndex"}],
    #    "freightAmount": 12.50 or null}
    staff_price_adjustments = Column(MutableDict.as_mutable(JSON), nullable=True)

    # Who generated the BC quote from the door configurator. Distinct from
    # user_id, which is the customer-portal account that owns the draft.
    # Populated even when External Document No. is a customer PO.
    creator_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    creator_email = Column(String(255), nullable=True)
    creator_tag = Column(String(35), nullable=True, index=True)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)
    submitted_at = Column(DateTime, nullable=True)

    # Relationships
    user = relationship("User", foreign_keys=[user_id], back_populates="saved_quote_configs")
    configurator_creator = relationship("User", foreign_keys=[creator_user_id])

    def __repr__(self):
        return f"<SavedQuoteConfig(id={self.id}, name={self.name}, submitted={self.is_submitted})>"


# ============================================================================
# HOME BUILDER / PROJECT MODELS
# ============================================================================

class Project(Base):
    """Projects - home builder multi-lot project management"""
    __tablename__ = "projects"

    id = Column(String(36), primary_key=True)  # UUID
    customer_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    status = Column(String(20), nullable=False, default='active')  # active, complete, cancelled
    billing_mode = Column(String(20), nullable=False, default='full')  # full, staged
    bc_quote_id = Column(String(100), nullable=True)
    bc_quote_number = Column(String(100), nullable=True)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    # Relationships
    customer = relationship("User", back_populates="projects")
    lots = relationship("ProjectLot", back_populates="project", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Project(id={self.id}, name={self.name}, status={self.status})>"


class ProjectLot(Base):
    """Project lots - individual lots within a home builder project"""
    __tablename__ = "project_lots"

    id = Column(String(36), primary_key=True)  # UUID
    project_id = Column(String(36), ForeignKey("projects.id"), nullable=False, index=True)
    lot_number = Column(String(100), nullable=False)
    address = Column(Text, nullable=True)
    door_config_id = Column(Integer, nullable=True)  # Optional link to SavedQuoteConfig
    door_spec = Column(JSON, nullable=True)
    stage = Column(Integer, nullable=True, index=True)  # null = full release
    lot_status = Column(String(20), nullable=False, default='quoted')  # quoted, released, ordered, shipped, complete
    bc_order_id = Column(String(100), nullable=True)
    bc_order_number = Column(String(100), nullable=True)
    bc_invoice_id = Column(String(100), nullable=True)
    bc_invoice_number = Column(String(100), nullable=True)
    install_referral_id = Column(String(36), nullable=True)  # FK to install_referrals.id (not enforced in model to avoid circular)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    # Relationships
    project = relationship("Project", back_populates="lots")

    def __repr__(self):
        return f"<ProjectLot(id={self.id}, lot={self.lot_number}, status={self.lot_status})>"


class InstallReferral(Base):
    """Install referrals - home builder install requests routed to subcontractors"""
    __tablename__ = "install_referrals"

    id = Column(String(36), primary_key=True)  # UUID
    customer_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    order_reference = Column(String(100), nullable=True)
    project_lot_id = Column(String(36), ForeignKey("project_lots.id"), nullable=True, index=True)
    site_address = Column(Text, nullable=False)
    site_contact_name = Column(String(255), nullable=False)
    site_contact_phone = Column(String(50), nullable=False)
    requested_date = Column(Date, nullable=True)
    access_notes = Column(Text, nullable=True)
    status = Column(String(20), nullable=False, default='new')  # new, scheduled, complete
    assigned_sub = Column(String(255), nullable=True)
    scheduled_date = Column(Date, nullable=True)
    internal_notes = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    # Relationships
    customer = relationship("User", back_populates="install_referrals")
    project_lot = relationship("ProjectLot", foreign_keys=[project_lot_id])

    def __repr__(self):
        return f"<InstallReferral(id={self.id}, status={self.status})>"


class CustomerInstallPricing(Base):
    """Per-customer installation pricing configuration"""
    __tablename__ = "customer_install_pricing"

    id = Column(Integer, primary_key=True, index=True)
    customer_id = Column(Integer, ForeignKey("users.id"), nullable=False, unique=True, index=True)

    # Residential flat rates by door area
    residential_small = Column(Numeric(10, 2), nullable=True)    # up to 90 sqft
    residential_medium = Column(Numeric(10, 2), nullable=True)   # 91-130 sqft
    residential_large = Column(Numeric(10, 2), nullable=True)    # 131-150 sqft

    # Commercial rates
    commercial_base_rate = Column(Numeric(10, 2), nullable=True)   # base rate up to 100 sqft
    commercial_sqft_rate = Column(Numeric(10, 2), nullable=True)   # per sqft above 100

    # Height limit for auto-quoting (doors taller than this require custom quote)
    max_auto_height = Column(Integer, nullable=False, default=168)  # 14' = 168"

    # Travel
    travel_rate_per_km = Column(Numeric(10, 2), nullable=True)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    # Relationships
    customer = relationship("User", foreign_keys=[customer_id])

    def __repr__(self):
        return f"<CustomerInstallPricing(id={self.id}, customer_id={self.customer_id})>"


# ============================================================================
# PRODUCTION TASK COMPLETION MODELS
# ============================================================================

class TaskCompletionStatus(enum.Enum):
    """Task completion status states"""
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    BLOCKED = "blocked"


class ProductionTask(Base):
    """Production tasks - line items within production orders for shop floor tracking"""
    __tablename__ = "production_tasks"

    id = Column(Integer, primary_key=True, index=True)
    production_order_id = Column(Integer, ForeignKey("production_orders.id"), nullable=True, index=True)

    # BC Reference
    bc_prod_order_no = Column(String(50), index=True)
    bc_line_no = Column(Integer)

    # Item details
    item_no = Column(String(100), index=True)
    description = Column(Text)
    quantity_required = Column(Float, default=1)
    quantity_completed = Column(Float, default=0)
    unit_of_measure = Column(String(20))

    # Material availability (display only - no BC reservation)
    material_available = Column(Float, default=0)
    material_needed = Column(Float, default=0)

    # Status tracking
    status = Column(
        SQLEnum(TaskCompletionStatus, values_callable=lambda x: [e.value for e in x]),
        default=TaskCompletionStatus.PENDING,
        index=True,
    )
    scheduled_date = Column(DateTime, index=True)
    completed_at = Column(DateTime)
    completed_by = Column(String(50))  # User ID who completed the task

    # BC sync tracking
    bc_synced = Column(Boolean, default=False)
    bc_sync_error = Column(Text)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    # Relationships
    production_order = relationship("ProductionOrder", foreign_keys=[production_order_id])

    def __repr__(self):
        return f"<ProductionTask(id={self.id}, item={self.item_no}, status={self.status.value})>"

    def to_dict(self):
        return {
            "id": self.id,
            "productionOrderId": self.production_order_id,
            "bcProdOrderNo": self.bc_prod_order_no,
            "bcLineNo": self.bc_line_no,
            "itemNo": self.item_no,
            "description": self.description,
            "quantityRequired": self.quantity_required,
            "quantityCompleted": self.quantity_completed,
            "unitOfMeasure": self.unit_of_measure,
            "materialAvailable": self.material_available,
            "materialNeeded": self.material_needed,
            "status": self.status.value,
            "scheduledDate": self.scheduled_date.isoformat() if self.scheduled_date else None,
            "completedAt": self.completed_at.isoformat() if self.completed_at else None,
            "completedBy": self.completed_by,
            "bcSynced": self.bc_synced,
        }


# ============================================================================
# AI CHAT MODELS
# ============================================================================

class Conversation(Base):
    """AI Chat conversations - groups messages into sessions"""
    __tablename__ = "conversations"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)

    # Conversation metadata
    title = Column(String(255))  # Auto-generated from first message
    is_active = Column(Boolean, default=True, index=True)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    user = relationship("User", foreign_keys=[user_id])
    messages = relationship("ChatMessage", back_populates="conversation", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Conversation(id={self.id}, title={self.title}, active={self.is_active})>"


class ChatMessage(Base):
    """Individual chat messages within a conversation"""
    __tablename__ = "chat_messages"

    id = Column(Integer, primary_key=True, index=True)
    conversation_id = Column(Integer, ForeignKey("conversations.id"), nullable=False, index=True)

    # Message content
    role = Column(String(20), nullable=False)  # 'user', 'assistant', 'tool_result'
    content = Column(Text, nullable=False)

    # Context when message was sent
    context = Column(JSON)  # { page: 'production_calendar', selectedDate: '2026-02-10', ... }

    # Actions taken (for assistant messages)
    actions_taken = Column(JSON)  # [{ tool: 'schedule_order', params: {...}, result: {...} }, ...]

    # Token usage tracking
    tokens_used = Column(Integer)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    # Relationships
    conversation = relationship("Conversation", back_populates="messages")

    def __repr__(self):
        return f"<ChatMessage(id={self.id}, role={self.role}, conv={self.conversation_id})>"

    def to_dict(self):
        return {
            "id": self.id,
            "conversationId": self.conversation_id,
            "role": self.role,
            "content": self.content,
            "context": self.context,
            "actionsTaken": self.actions_taken,
            "tokensUsed": self.tokens_used,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


# ============================================================================
# APPLICATION SETTINGS MODELS
# ============================================================================

class QuoteSnapshot(Base):
    """Stores the original configurator output when a BC quote is created"""
    __tablename__ = "quote_snapshots"

    id = Column(Integer, primary_key=True, index=True)
    bc_quote_id = Column(String(100), unique=True, nullable=False, index=True)
    bc_quote_number = Column(String(50), index=True)
    source = Column(String(20), nullable=False)  # "admin" or "customer"

    # Original configurator output
    original_lines = Column(JSON)  # The all_lines list at generation time
    original_line_pricing = Column(JSON)  # The line_pricing with prices from BC
    original_pricing_totals = Column(JSON)  # {subtotal, tax, total}
    door_configs = Column(JSON)  # Simplified door configs for AI context

    # Context
    bc_customer_id = Column(String(100), nullable=True)
    pricing_tier = Column(String(50), nullable=True)
    saved_config_id = Column(Integer, ForeignKey("saved_quote_configs.id"), nullable=True)

    # Configurator creator. Queryable when the BC External Document No. is a
    # customer PO rather than the creator tag.
    creator_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    creator_email = Column(String(255), nullable=True)
    creator_tag = Column(String(35), nullable=True, index=True)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    # Relationships
    reviews = relationship("QuoteReview", back_populates="snapshot", cascade="all, delete-orphan")
    creator = relationship("User", foreign_keys=[creator_user_id])

    def __repr__(self):
        return f"<QuoteSnapshot(id={self.id}, bc_quote={self.bc_quote_number}, source={self.source})>"


class ConfiguratorQuoteCounter(Base):
    """Per-creator running count of configurator quotes.

    ``counter_key`` is ``user:<id>`` for a staff login and ``email`` for the
    unattended email auto-quote path. ``last_issued`` is the last NNNN handed
    out. Advanced with one upsert so concurrent Generate clicks stay unique.
    """
    __tablename__ = "configurator_quote_counters"

    counter_key = Column(String(64), primary_key=True)
    last_issued = Column(Integer, nullable=False, default=0, server_default="0")

    def __repr__(self):
        return f"<ConfiguratorQuoteCounter(key={self.counter_key}, last={self.last_issued})>"


class QuoteReview(Base):
    """Stores each comparison result between original snapshot and current BC quote"""
    __tablename__ = "quote_reviews"

    id = Column(Integer, primary_key=True, index=True)
    snapshot_id = Column(Integer, ForeignKey("quote_snapshots.id"), nullable=False, index=True)

    # Current BC state at review time
    bc_lines_at_review = Column(JSON)  # BC quote lines fetched at review time

    # Diff result
    diff_result = Column(JSON)  # {added, removed, modified, unchanged_count, summary}

    # AI analysis
    ai_analysis = Column(JSON, nullable=True)  # patterns, code suggestions, confidence

    # Review metadata
    reviewed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    review_notes = Column(Text, nullable=True)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    # Relationships
    snapshot = relationship("QuoteSnapshot", back_populates="reviews")
    reviewer = relationship("User", foreign_keys=[reviewed_by])

    def __repr__(self):
        return f"<QuoteReview(id={self.id}, snapshot={self.snapshot_id})>"


class AppSettings(Base):
    """Application-wide settings storage"""
    __tablename__ = "app_settings"

    id = Column(Integer, primary_key=True, index=True)
    setting_key = Column(String(100), unique=True, nullable=False, index=True)
    setting_value = Column(JSON, nullable=False)
    description = Column(String(500), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    # Relationships
    updated_by_user = relationship("User", foreign_keys=[updated_by])

    def __repr__(self):
        return f"<AppSettings(key={self.setting_key}, updated_at={self.updated_at})>"

    def to_dict(self):
        return {
            "id": self.id,
            "settingKey": self.setting_key,
            "settingValue": self.setting_value,
            "description": self.description,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
            "updatedBy": self.updated_by,
        }


class SOTimelineSnapshot(Base):
    """Weekly on-target snapshot for an open sales order.

    Written once per (sales order, ISO week) by the daily planning-workbook job
    so the Timeline tab can show week-over-week movement (e.g. GREEN -> AMBER as a
    project slips). Upsert keyed on (so_number, week_ending): re-runs within the
    same week overwrite, and the row finalizes when the week ends.
    """
    __tablename__ = "so_timeline_snapshot"
    __table_args__ = (
        UniqueConstraint("so_number", "week_ending", name="uq_so_timeline_week"),
    )

    id = Column(Integer, primary_key=True, index=True)
    so_number = Column(String(50), nullable=False, index=True)
    week_ending = Column(Date, nullable=False, index=True)  # Sunday of the ISO week
    rag = Column(String(10), nullable=False)                # 'red' | 'amber' | 'green'
    requested_delivery_date = Column(Date, nullable=True)
    short_item_count = Column(Integer, nullable=False, default=0)
    status = Column(String(50), nullable=True)              # BC SO status string
    snapshot_json = Column(JSON, nullable=True)             # full computed row for audit/detail
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<SOTimelineSnapshot(so={self.so_number}, week={self.week_ending}, rag={self.rag})>"

    def to_dict(self):
        return {
            "soNumber": self.so_number,
            "weekEnding": self.week_ending.isoformat() if self.week_ending else None,
            "rag": self.rag,
            "requestedDeliveryDate": self.requested_delivery_date.isoformat() if self.requested_delivery_date else None,
            "shortItemCount": self.short_item_count,
            "status": self.status,
        }


# ============================================================================
# OPENDC PLATFORM MODELS (Catalog, Agents, Inventory, PO)
# ============================================================================

class CatalogStatus(enum.Enum):
    """Status of a part in the catalog"""
    PENDING_REVIEW = "pending_review"
    ACTIVE = "active"
    INACTIVE = "inactive"
    DISCONTINUED = "discontinued"


class SpecialOrderStatus(enum.Enum):
    """Status of a special order request"""
    PENDING = "pending"
    QUOTED = "quoted"
    ORDERED = "ordered"
    RECEIVED = "received"
    CANCELLED = "cancelled"


class DemandSignalType(enum.Enum):
    """Types of inventory demand signals"""
    CRITICAL_STOCKOUT = "critical_stockout"
    REORDER_NEEDED = "reorder_needed"
    DEMAND_SIGNAL = "demand_signal"


class POAgentMode(enum.Enum):
    """PO Agent operation modes"""
    DRAFT_ONLY = "draft_only"
    PENDING_APPROVAL = "pending_approval"
    AUTO_APPROVE = "auto_approve"


class POStatus(enum.Enum):
    """PO draft status"""
    DRAFT = "draft"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUBMITTED = "submitted"
    FAILED = "failed"


class Part(Base):
    """Core parts catalog — items extracted from BC, classified and enriched"""
    __tablename__ = "parts"

    id = Column(Integer, primary_key=True, index=True)

    # BC reference
    bc_item_id = Column(String(100), nullable=True, index=True)
    bc_item_number = Column(String(100), nullable=False, index=True)
    bc_description = Column(String(500), nullable=True)

    # Classification
    category = Column(String(50), nullable=False, index=True)  # spring, panel, track, hardware, etc.
    subcategory = Column(String(50), nullable=True)

    # Enriched attributes (JSONB-style)
    attributes = Column(JSON, nullable=True)  # wire_size, coil_diameter, wind_direction, color, etc.

    # Pricing
    unit_cost = Column(Numeric(10, 2), nullable=True)
    retail_price = Column(Numeric(10, 2), nullable=True)

    # Supplier
    vendor_id = Column(String(100), nullable=True)
    vendor_name = Column(String(255), nullable=True)
    lead_time_days = Column(Integer, nullable=True)

    # Compatibility
    compatibility = Column(JSON, nullable=True)  # door models, lift types, etc.

    # Status
    catalog_status = Column(
        String(30), nullable=False, default="pending_review", index=True
    )

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<Part(id={self.id}, item={self.bc_item_number}, cat={self.category})>"


class DrumType(Base):
    """Drum radius reference for torque calculations"""
    __tablename__ = "drum_types"

    id = Column(Integer, primary_key=True, index=True)
    drum_model = Column(String(50), nullable=False, unique=True)
    radius_inches = Column(Float, nullable=False)
    lift_type = Column(String(30), nullable=False)  # standard, high_lift, vertical
    max_door_height_inches = Column(Integer, nullable=True)
    description = Column(String(255), nullable=True)

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<DrumType(model={self.drum_model}, radius={self.radius_inches})>"


class DoorWeightDefault(Base):
    """Weight lookup by door dimensions and material"""
    __tablename__ = "door_weight_defaults"

    id = Column(Integer, primary_key=True, index=True)
    door_model = Column(String(50), nullable=False, index=True)
    width_inches = Column(Integer, nullable=False)
    height_inches = Column(Integer, nullable=False)
    weight_lbs = Column(Float, nullable=False)
    material = Column(String(50), nullable=True)  # insulated, non-insulated, etc.

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<DoorWeightDefault(model={self.door_model}, {self.width_inches}x{self.height_inches}, {self.weight_lbs}lbs)>"


class WireSizeConstraint(Base):
    """IPPT ranges per wire size / inside diameter / cycle rating"""
    __tablename__ = "wire_size_constraints"

    id = Column(Integer, primary_key=True, index=True)
    wire_diameter = Column(Float, nullable=False)
    inside_diameter = Column(Float, nullable=False)
    cycle_rating = Column(Integer, nullable=False)  # 10000, 15000, 20000, 25000, 50000, 100000
    min_ippt = Column(Float, nullable=True)
    max_ippt = Column(Float, nullable=True)

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<WireSizeConstraint(wire={self.wire_diameter}, ID={self.inside_diameter}, cycles={self.cycle_rating})>"


class StockedInsideDiameter(Base):
    """Stocked coil inside diameters — 4 fixed rows"""
    __tablename__ = "stocked_inside_diameters"

    id = Column(Integer, primary_key=True, index=True)
    inside_diameter = Column(Float, nullable=False, unique=True)
    description = Column(String(100), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<StockedInsideDiameter(ID={self.inside_diameter})>"


class BCStagingItem(Base):
    """Catalog builder extraction staging — raw BC items before classification"""
    __tablename__ = "bc_staging"

    id = Column(Integer, primary_key=True, index=True)

    # BC raw data
    bc_item_id = Column(String(100), nullable=False, index=True)
    bc_item_number = Column(String(100), nullable=False, index=True)
    bc_description = Column(String(500), nullable=True)
    bc_unit_cost = Column(Numeric(10, 2), nullable=True)
    bc_unit_price = Column(Numeric(10, 2), nullable=True)
    bc_inventory = Column(Float, nullable=True)
    bc_raw_data = Column(JSON, nullable=True)

    # Processing state
    is_processed = Column(Boolean, nullable=False, default=False, index=True)
    classified_category = Column(String(50), nullable=True)
    enriched_attributes = Column(JSON, nullable=True)
    processing_notes = Column(Text, nullable=True)

    # Pipeline tracking
    pipeline_run_id = Column(String(50), nullable=True, index=True)

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    processed_at = Column(DateTime, nullable=True)

    def __repr__(self):
        return f"<BCStagingItem(item={self.bc_item_number}, processed={self.is_processed})>"


class CatalogReviewItem(Base):
    """Items needing human review/classification"""
    __tablename__ = "catalog_review_queue"

    id = Column(Integer, primary_key=True, index=True)

    # Reference to staging
    staging_id = Column(Integer, ForeignKey("bc_staging.id"), nullable=True)
    bc_item_number = Column(String(100), nullable=False, index=True)
    bc_description = Column(String(500), nullable=True)

    # Review context
    reason = Column(String(100), nullable=False)  # unknown_prefix, ambiguous_classification, etc.
    suggested_category = Column(String(50), nullable=True)
    suggested_attributes = Column(JSON, nullable=True)

    # Resolution
    is_resolved = Column(Boolean, nullable=False, default=False, index=True)
    resolved_category = Column(String(50), nullable=True)
    resolved_attributes = Column(JSON, nullable=True)
    resolved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    resolved_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    # Relationships
    staging_item = relationship("BCStagingItem", foreign_keys=[staging_id])
    resolver = relationship("User", foreign_keys=[resolved_by])

    def __repr__(self):
        return f"<CatalogReviewItem(item={self.bc_item_number}, resolved={self.is_resolved})>"


class DuplicateCandidate(Base):
    """Deduplication flagging — potential duplicate parts"""
    __tablename__ = "duplicate_candidates"

    id = Column(Integer, primary_key=True, index=True)

    # The two items being compared
    item_a_number = Column(String(100), nullable=False, index=True)
    item_b_number = Column(String(100), nullable=False, index=True)
    item_a_id = Column(Integer, ForeignKey("parts.id"), nullable=True)
    item_b_id = Column(Integer, ForeignKey("parts.id"), nullable=True)

    # Similarity scoring
    similarity_score = Column(Float, nullable=False)  # 0.0 to 1.0
    match_reasons = Column(JSON, nullable=True)  # ["same_attributes", "similar_description", etc.]

    # Resolution
    is_resolved = Column(Boolean, nullable=False, default=False, index=True)
    resolution = Column(String(50), nullable=True)  # keep_both, merge, discard_b
    resolved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    resolved_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    # Relationships
    part_a = relationship("Part", foreign_keys=[item_a_id])
    part_b = relationship("Part", foreign_keys=[item_b_id])
    resolver = relationship("User", foreign_keys=[resolved_by])

    def __repr__(self):
        return f"<DuplicateCandidate(A={self.item_a_number}, B={self.item_b_number}, score={self.similarity_score})>"


class SpecialOrderRequest(Base):
    """Spring specs that can't be fulfilled from catalog"""
    __tablename__ = "special_order_queue"

    id = Column(Integer, primary_key=True, index=True)

    # Customer reference
    customer_user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    bc_customer_id = Column(String(100), nullable=True)

    # Spring specification
    wire_diameter = Column(Float, nullable=False)
    coil_diameter = Column(Float, nullable=False)
    spring_length = Column(Float, nullable=False)
    wind_direction = Column(String(5), nullable=False)  # LH or RH
    quantity = Column(Integer, nullable=False, default=1)
    spring_type = Column(String(10), nullable=True)  # SP10, SP11

    # Door context
    door_width = Column(Float, nullable=True)
    door_height = Column(Float, nullable=True)
    door_weight = Column(Float, nullable=True)

    # Calculation context
    calculation_data = Column(JSON, nullable=True)  # full spring calc output

    # Status tracking
    status = Column(
        String(20), nullable=False, default="pending", index=True
    )
    admin_notes = Column(Text, nullable=True)
    quoted_price = Column(Numeric(10, 2), nullable=True)
    quoted_lead_time_days = Column(Integer, nullable=True)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    # Relationships
    customer = relationship("User", foreign_keys=[customer_user_id])

    def __repr__(self):
        return f"<SpecialOrderRequest(id={self.id}, wire={self.wire_diameter}, status={self.status})>"


class DemandSignal(Base):
    """Inventory review agent output — demand signals for restocking"""
    __tablename__ = "demand_signals"

    id = Column(Integer, primary_key=True, index=True)

    # Part reference
    part_id = Column(Integer, ForeignKey("parts.id"), nullable=True)
    bc_item_number = Column(String(100), nullable=False, index=True)

    # Signal details
    signal_type = Column(
        String(30), nullable=False, index=True
    )  # critical_stockout, reorder_needed, demand_signal
    severity = Column(Integer, nullable=False, default=5)  # 1-10, 10 = most urgent

    # Inventory snapshot at signal time
    current_stock = Column(Float, nullable=True)
    reorder_point = Column(Float, nullable=True)
    avg_daily_demand = Column(Float, nullable=True)
    days_of_stock = Column(Float, nullable=True)

    # Recommended action
    recommended_qty = Column(Float, nullable=True)
    recommended_vendor = Column(String(255), nullable=True)
    estimated_lead_time_days = Column(Integer, nullable=True)

    # Status
    is_acknowledged = Column(Boolean, nullable=False, default=False, index=True)
    acknowledged_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    acknowledged_at = Column(DateTime, nullable=True)
    linked_po_id = Column(Integer, nullable=True)  # linked to po_agent_log if PO was generated

    # Pipeline tracking
    review_run_id = Column(String(50), nullable=True, index=True)

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    # Relationships
    part = relationship("Part", foreign_keys=[part_id])
    acknowledger = relationship("User", foreign_keys=[acknowledged_by])

    def __repr__(self):
        return f"<DemandSignal(item={self.bc_item_number}, type={self.signal_type}, severity={self.severity})>"


class PublicQuoteRequest(Base):
    """Public quote requests from the embeddable door designer widget"""
    __tablename__ = "public_quote_requests"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    email = Column(String(255), nullable=False, index=True)
    phone = Column(String(50), nullable=True)
    postal_code = Column(String(20), nullable=True)
    notes = Column(Text, nullable=True)
    door_config = Column(JSON, nullable=False)  # Full door configuration
    door_image = Column(Text, nullable=True)  # PNG data URL of the configured door
    source = Column(String(50), default='widget')  # 'widget', 'website', etc.
    status = Column(String(20), default='new')  # new, contacted, converted, archived
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<PublicQuoteRequest(id={self.id}, name={self.name}, email={self.email}, status={self.status})>"


class POAgentLog(Base):
    """PO tracking — drafts, approvals, rejections for learning"""
    __tablename__ = "po_agent_log"

    id = Column(Integer, primary_key=True, index=True)

    # Vendor
    vendor_id = Column(String(100), nullable=True)
    vendor_name = Column(String(255), nullable=False)

    # PO details
    status = Column(
        String(20), nullable=False, default="draft", index=True
    )  # draft, approved, rejected, submitted, failed
    total_amount = Column(Numeric(10, 2), nullable=True)
    currency = Column(String(10), nullable=False, default="CAD")

    # Line items
    line_items = Column(JSON, nullable=False)  # [{bc_item_number, qty, unit_cost, description}, ...]

    # Source signals
    demand_signal_ids = Column(JSON, nullable=True)  # [signal_id, ...]

    # BC reference (after submission)
    bc_po_id = Column(String(100), nullable=True)
    bc_po_number = Column(String(50), nullable=True)

    # Approval workflow
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    rejected_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    rejected_at = Column(DateTime, nullable=True)
    rejection_reason = Column(Text, nullable=True)

    # Pipeline tracking
    po_run_id = Column(String(50), nullable=True, index=True)

    # Nightly auto-PO (see auto_po_service). is_auto marks a PO the nightly job
    # drafted straight in BC (Draft status, never emailed). so_allocations records
    # which sales orders each line was bought for — {so_number: [{item_no, qty}]} —
    # both for the human-readable comment lines on the PO and for the production
    # schedule's SO->PO linkage (po_so_link_service). bc_status caches the BC-side
    # document status at creation ("Draft") so downstream views don't re-fetch.
    is_auto = Column(Boolean, nullable=False, default=False, server_default="0")
    so_allocations = Column(JSON, nullable=True)
    bc_status = Column(String(20), nullable=True)

    # Vendor email delivery (purchasing tool)
    emailed_to = Column(String(255), nullable=True)
    emailed_at = Column(DateTime, nullable=True)

    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)
    submitted_at = Column(DateTime, nullable=True)

    # Relationships
    approver = relationship("User", foreign_keys=[approved_by])
    rejector = relationship("User", foreign_keys=[rejected_by])

    def __repr__(self):
        return f"<POAgentLog(id={self.id}, vendor={self.vendor_name}, status={self.status})>"


class AutoPoSnapshot(Base):
    """Per-sales-order-line watermark for the nightly auto-PO job.

    The nightly run only acts on *new* committed demand, so it needs to
    remember what each open sales-order line looked like last time. One row
    per (so_number, sequence):

      outstanding_seen — the line's outstanding qty (quantity - shippedQuantity)
                         at the last run; used to notice increases.
      covered_qty      — how much of this line the job has already drafted POs
                         for. Next run drafts at most (outstanding - covered_qty),
                         so a line is never ordered twice even across snapshot
                         loss (the demand engine's open-PO netting is the second
                         independent guard).

    Rows for lines that no longer appear on any open SO are pruned each run.
    """
    __tablename__ = "auto_po_snapshot"

    so_number = Column(String(50), primary_key=True)
    sequence = Column(Integer, primary_key=True)
    item_no = Column(String(50), nullable=False, index=True)
    outstanding_seen = Column(Float, nullable=False, default=0.0)
    covered_qty = Column(Float, nullable=False, default=0.0)
    first_seen_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_seen_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_run_id = Column(String(50), nullable=True)

    def __repr__(self):
        return (f"<AutoPoSnapshot({self.so_number}/{self.sequence} {self.item_no} "
                f"seen={self.outstanding_seen} covered={self.covered_qty})>")


class ItemVendorMap(Base):
    """Item → preferred vendor mapping used to group purchasing by vendor.

    Resolved with source precedence (highest first):
      manual  — set by a purchaser in the UI; never auto-overwritten
      bc      — pulled from the BC item card's default Vendor No.
      history — derived from open + posted purchase orders/invoices
    """
    __tablename__ = "item_vendor_map"

    bc_item_number = Column(String(100), primary_key=True)
    vendor_no = Column(String(50), nullable=True)
    vendor_name = Column(String(255), nullable=True)
    source = Column(String(20), nullable=False, default="history")
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<ItemVendorMap(item={self.bc_item_number}, vendor={self.vendor_name}, src={self.source})>"


class CutFeedback(Base):
    """Human verdicts on cutting-stock recommendations — the learning spine.

    Append-only event log (like POAgentLog): each row is ONE verdict a person
    gave on ONE cut opportunity — approve it, reject it, or note a change — with
    the reason and a full snapshot of the recommendation. Nothing here is a hard
    constraint; these are the raw signal. Rules ("never cut this family") are
    DERIVED from patterns across many verdicts and only take effect after Joey
    approves them, so one offhand note can never silently suppress a product
    line.

    The cut pair (donor_sku -> target_sku) is the stable identity: the same pair
    recurs across many sales orders, and accumulated verdicts on it are what
    teach the engine. so_number is the context the verdict arose in, not the
    key. Query latest-by-created_at for "the current call on this opportunity",
    or group by the pair to build a rule.
    """
    __tablename__ = "cut_feedback"

    id = Column(Integer, primary_key=True, index=True)

    # The cut pair — stable identity for rule-building.
    target_sku = Column(String(50), nullable=False, index=True)   # what we needed
    donor_sku = Column(String(50), nullable=False, index=True)    # what we'd cut it from
    cut_family = Column(String(60), nullable=True, index=True)     # denormalised for grouping

    # Context the verdict arose in.
    so_number = Column(String(50), nullable=True, index=True)
    qty_pieces = Column(Integer, nullable=True)
    scrap_inches = Column(Numeric(10, 2), nullable=True)

    # The verdict.
    verdict = Column(String(20), nullable=False, index=True)      # approved | rejected | modified
    reason = Column(Text, nullable=True)                          # why — the learning signal

    # Full recommendation snapshot for audit + learning.
    opportunity_json = Column(JSON, nullable=True)

    # Provenance: portal = Joey reviewing; excel = purchaser's workbook note.
    source = Column(String(30), nullable=False, default="portal")
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    author = relationship("User", foreign_keys=[created_by])

    def __repr__(self):
        return (f"<CutFeedback(id={self.id}, {self.donor_sku}->{self.target_sku}, "
                f"verdict={self.verdict})>")

    def to_dict(self):
        return {
            "id": self.id,
            "targetSku": self.target_sku,
            "donorSku": self.donor_sku,
            "cutFamily": self.cut_family,
            "soNumber": self.so_number,
            "qtyPieces": self.qty_pieces,
            "scrapInches": float(self.scrap_inches) if self.scrap_inches is not None else None,
            "verdict": self.verdict,
            "reason": self.reason,
            "source": self.source,
            "createdBy": self.created_by,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class ItemLeadTime(Base):
    """Purchaser-entered lead time per item, in days.

    Routes around BC's unpublished PurchRcptHeader web service (which leaves the
    demand engine's vendor-level lead_time_days blank) AND is better data: it
    captures the lead time QUOTED at order time, item-specific, not just a
    historical vendor average. Feeds portal delivery-date projections.

    Upserted per (item_no, vendor_no) — latest value wins, with updated_at and
    author preserved so a stale entry is visible. vendor_no null = a general
    item lead time not tied to a specific supplier.
    """
    __tablename__ = "item_lead_time"
    __table_args__ = (
        UniqueConstraint("item_no", "vendor_no", name="uq_item_lead_time"),
    )

    id = Column(Integer, primary_key=True, index=True)
    item_no = Column(String(50), nullable=False, index=True)
    vendor_no = Column(String(50), nullable=True)
    lead_time_days = Column(Integer, nullable=False)
    note = Column(Text, nullable=True)
    source = Column(String(30), nullable=False, default="portal")  # portal | excel
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    author = relationship("User", foreign_keys=[created_by])

    def __repr__(self):
        return f"<ItemLeadTime(item={self.item_no}, days={self.lead_time_days})>"

    def to_dict(self):
        return {
            "id": self.id,
            "itemNo": self.item_no,
            "vendorNo": self.vendor_no,
            "leadTimeDays": self.lead_time_days,
            "note": self.note,
            "source": self.source,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class CutWorkOrder(Base):
    """A per-sales-order cut plan, approved yay/nay, then posted as inventory.

    Proposed work orders are computed LIVE from the cutting analysis and are not
    stored — only a DECIDED work order (approved / rejected / posted) persists
    here, the same way the buy-list is live but POAgentLog records what was
    acted on. One work order = every cut + inventory move that makes one SO
    shippable, which is why the queue is ordered by invoiceable value.

    The ``journal_json`` is the tagged item-journal spec — the negative
    adjustment on each donor stick and the positive adjustments on the pieces
    produced (job sections + received offcuts). Tagging every cut as a distinct
    CUT document is what turns the item ledger into a clean, auditable, mineable
    cut history — historically cuts were indistinguishable from count
    reconciliations. ``posted_document_no`` is filled once the move hits BC.
    """
    __tablename__ = "cut_work_order"

    id = Column(Integer, primary_key=True, index=True)
    so_number = Column(String(50), nullable=False, index=True)

    # proposed | approved | rejected | posted | canceled
    status = Column(String(20), nullable=False, default="approved", index=True)

    makes_invoiceable = Column(Boolean, nullable=False, default=False)
    purchase_avoided = Column(Numeric(12, 2), nullable=True)

    plan_json = Column(JSON, nullable=True)      # the cut recommendations, snapshot
    journal_json = Column(JSON, nullable=True)   # neg/pos item-journal adjustment lines

    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    rejected_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    rejected_at = Column(DateTime, nullable=True)
    reason = Column(Text, nullable=True)

    posted_at = Column(DateTime, nullable=True)
    posted_document_no = Column(String(50), nullable=True)  # BC doc once the move is posted

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    approver = relationship("User", foreign_keys=[approved_by])
    rejector = relationship("User", foreign_keys=[rejected_by])

    def __repr__(self):
        return f"<CutWorkOrder(so={self.so_number}, status={self.status})>"

    def to_dict(self):
        return {
            "id": self.id,
            "soNumber": self.so_number,
            "status": self.status,
            "makesInvoiceable": self.makes_invoiceable,
            "purchaseAvoided": float(self.purchase_avoided) if self.purchase_avoided is not None else None,
            "plan": self.plan_json,
            "journal": self.journal_json,
            "postedDocumentNo": self.posted_document_no,
            "reason": self.reason,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class CutRule(Base):
    """A human-approved cutting rule derived from accumulated verdicts.

    The learning loop's OUTPUT: when a donor->target cut (or a whole family) is
    rejected over and over, the system PROPOSES a rule; Joey approves it, and
    only then does it take effect — the solver stops proposing that cut. This is
    the deliberate gate that keeps one offhand rejection from silently
    suppressing a product line: verdicts are the raw signal, rules are the
    ratified policy, and nothing becomes policy without an explicit approval.

    scope 'pair'   -> suppress exactly donor_sku -> target_sku
    scope 'family' -> suppress any cut in cut_family (never cut this family)
    """
    __tablename__ = "cut_rule"

    id = Column(Integer, primary_key=True, index=True)
    scope = Column(String(10), nullable=False, default="pair")   # pair | family
    action = Column(String(20), nullable=False, default="suppress")
    donor_sku = Column(String(50), nullable=True, index=True)
    target_sku = Column(String(50), nullable=True, index=True)
    cut_family = Column(String(60), nullable=True, index=True)
    reason = Column(Text, nullable=True)
    active = Column(Boolean, nullable=False, default=True, index=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    author = relationship("User", foreign_keys=[created_by])

    def __repr__(self):
        tgt = self.cut_family if self.scope == "family" else f"{self.donor_sku}->{self.target_sku}"
        return f"<CutRule({self.scope} {self.action} {tgt} active={self.active})>"

    def to_dict(self):
        return {
            "id": self.id, "scope": self.scope, "action": self.action,
            "donorSku": self.donor_sku, "targetSku": self.target_sku,
            "cutFamily": self.cut_family, "reason": self.reason,
            "active": self.active,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class EmailCampaign(Base):
    """Log of weekly email campaigns sent via Mailchimp"""
    __tablename__ = "email_campaigns"

    id = Column(Integer, primary_key=True, index=True)
    subject = Column(String(500), nullable=False)
    mailchimp_campaign_id = Column(String(100), nullable=True)
    recipient_count = Column(Integer, default=0)
    brief_summary = Column(String(200), nullable=True)
    sent_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    sent_at = Column(DateTime, default=datetime.utcnow)
    # 'sent' (went out) | 'scheduled' (built as a Mailchimp draft, queued for the
    # portal's email_send_queue job to send at scheduled_at) | 'canceled' | 'error'
    status = Column(String(20), nullable=False, default="sent", server_default="sent")
    # UTC release time for portal-scheduled campaigns; null for immediate sends
    scheduled_at = Column(DateTime, nullable=True)

    sender = relationship("User", foreign_keys=[sent_by])

    def __repr__(self):
        return f"<EmailCampaign(id={self.id}, subject='{self.subject}')>"


class ExternalApiKey(Base):
    """API key granting access to the `/api/external/*` surface (SQB phase).

    Each row corresponds to one Service.AI-side consumer (one row per
    supplier-account-code in v1). Plaintext is hashed via bcrypt and
    only ever returned once at create time. `key_prefix` is the first
    12 chars of the plaintext so the admin UI has a stable display
    handle without holding the secret.
    """

    __tablename__ = "external_api_keys"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    key_prefix = Column(String(12), nullable=False, index=True)
    key_hash = Column(String(255), nullable=False)
    supplier_account_code = Column(String(80), nullable=False, index=True)
    status = Column(String(20), nullable=False, default="active", index=True)
    rate_limit_rpm = Column(Integer, nullable=False, default=600)
    created_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    creator = relationship("User", foreign_keys=[created_by_user_id])
    revoker = relationship("User", foreign_keys=[revoked_by_user_id])

    def __repr__(self):
        return (
            f"<ExternalApiKey(id={self.id}, name='{self.name}', "
            f"prefix='{self.key_prefix}', status='{self.status}')>"
        )


class ExternalQuoteCommit(Base):
    """Idempotency record for `POST /api/external/quotes` (SQB-05).

    One row per Service.AI `external_quote_id`. The UNIQUE constraint
    is the load-bearing piece — concurrent commit attempts with the
    same external id all collapse to one row, and only the winning
    insert gets to actually call BC. Subsequent reads of the same id
    return the cached bc_quote_id + supplier_quote_ref without any BC
    traffic.
    """

    __tablename__ = "external_quote_commits"

    id = Column(Integer, primary_key=True, index=True)
    external_quote_id = Column(String(80), nullable=False, unique=True)
    api_key_id = Column(
        Integer, ForeignKey("external_api_keys.id", ondelete="SET NULL"), nullable=True
    )
    supplier_account_code = Column(String(80), nullable=False, index=True)
    bc_quote_id = Column(String(100), nullable=True, index=True)
    supplier_quote_ref = Column(String(100), nullable=True)
    # QOC-03: order-conversion side of the same row. Null until /convert-to-order succeeds.
    bc_order_id = Column(String(100), nullable=True, index=True)
    bc_order_ref = Column(String(100), nullable=True)
    converted_at = Column(DateTime(timezone=True), nullable=True)
    # TD-SQB-A8: void-side of the same row. Null until /void succeeds.
    voided_at = Column(DateTime(timezone=True), nullable=True)
    void_reason = Column(Text, nullable=True)
    status = Column(String(20), nullable=False, default="in_progress", index=True)
    request_hash = Column(String(64), nullable=True)
    failure_reason = Column(Text, nullable=True)
    item_count = Column(Integer, nullable=False, default=0)
    subtotal_cents = Column(Integer, nullable=False, default=0)
    currency = Column(String(3), nullable=False, default="CAD")
    valid_until = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )
    committed_at = Column(DateTime(timezone=True), nullable=True)

    api_key = relationship("ExternalApiKey")

    def __repr__(self):
        return (
            f"<ExternalQuoteCommit(id={self.id}, ext='{self.external_quote_id}', "
            f"ref='{self.supplier_quote_ref}', status='{self.status}')>"
        )


class ExternalPurchaseOrder(Base):
    """Idempotency record for `POST /api/external/purchase-orders` (BCB-02).

    One row per Service.AI `external_po_id`. The UNIQUE constraint collapses
    concurrent / retried create attempts to a single BC purchase order — only
    the winning insert calls BC; later calls return the cached bc_po_number.
    Mirrors ExternalQuoteCommit.
    """

    __tablename__ = "external_purchase_orders"

    id = Column(Integer, primary_key=True, index=True)
    external_po_id = Column(String(80), nullable=False, unique=True)
    api_key_id = Column(
        Integer, ForeignKey("external_api_keys.id", ondelete="SET NULL"), nullable=True
    )
    supplier_account_code = Column(String(80), nullable=False, index=True)
    bc_po_id = Column(String(100), nullable=True, index=True)
    bc_po_number = Column(String(100), nullable=True)
    status = Column(String(20), nullable=False, default="in_progress", index=True)
    request_hash = Column(String(64), nullable=True)
    failure_reason = Column(Text, nullable=True)
    item_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    committed_at = Column(DateTime(timezone=True), nullable=True)

    def __repr__(self):
        return (
            f"<ExternalPurchaseOrder(id={self.id}, ext='{self.external_po_id}', "
            f"bc_po='{self.bc_po_number}', status='{self.status}')>"
        )


class ExternalCallLog(Base):
    """Audit/observability log of every `/api/external/*` request (TD-QOC-A8).

    Recorded by the external-call middleware (see main.py): method, path,
    HTTP status, latency, and the X-Service-AI-Key PREFIX (never the full key)
    for attribution. Useful for billing, rate-limit tuning, and debugging the
    Service.AI ↔ BC AI Agent integration.
    """

    __tablename__ = "external_call_log"

    id = Column(Integer, primary_key=True, index=True)
    method = Column(String(10), nullable=False)
    path = Column(String(300), nullable=False, index=True)
    status_code = Column(Integer, nullable=False, index=True)
    latency_ms = Column(Integer, nullable=False, default=0)
    key_prefix = Column(String(20), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True)

    def __repr__(self):
        return f"<ExternalCallLog({self.method} {self.path} -> {self.status_code} {self.latency_ms}ms)>"


class PurchasingBrief(Base):
    """The morning narrative brief — one AI-written readout of the day's numbers.

    The buy list, the RAG board, and the cut queue each answer one question
    well; nobody reads three of them before 7am. This row is the joined-up
    version: an LLM reads a compact FACTS snapshot of all three plus a
    day-over-day diff, and writes what to buy today, what's at risk, what
    changed, and what needs a decision.

    ``facts_json`` is the deterministic input the model saw (kept so a brief is
    reproducible and so tomorrow's run can diff against it — the diff is
    computed in Python, never by the model). ``brief_json`` is the narrative it
    wrote. One row per generation; the digest email and the planning workbook
    both read the most recent, so they tell the same story.
    """

    __tablename__ = "purchasing_brief"

    id = Column(Integer, primary_key=True, index=True)
    as_of = Column(Date, nullable=False, index=True)
    generated_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)

    facts_json = Column(JSON, nullable=True)    # deterministic snapshot fed to the model
    diff_json = Column(JSON, nullable=True)     # computed change vs the previous brief
    brief_json = Column(JSON, nullable=True)    # the narrative the model wrote

    model = Column(String(60), nullable=True)
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    error = Column(Text, nullable=True)         # set when generation failed (facts still stored)

    def __repr__(self):
        return f"<PurchasingBrief(as_of={self.as_of}, model={self.model})>"


class IncomingInvoice(Base):
    """One row per vendor invoice pulled from the monitored mailbox.

    Tracks the whole pipeline for one attachment: Claude's extraction,
    vendor/PO/GL matching, and the resulting BC purchase invoice (created as
    Draft — this table never posts anything, it only tracks what was staged
    and how confident the match was). `status='pending'` means a human needs
    to resolve something (usually an unmatched vendor) before a BC invoice
    can even be created, since the header requires a vendorId.

    `match_type`: 'po' (line-matched to an open PO), 'gl' (coded to a GL
    account via `gl_account_suggested`), 'unmatched' (no vendor/PO/GL signal
    — needs a human), or null before matching runs.

    (source_email_id, attachment_filename) is the idempotency key — the
    intake job re-checks it before processing, so a re-run over the same
    inbox window never double-creates.
    """

    __tablename__ = "incoming_invoices"

    id = Column(Integer, primary_key=True, index=True)

    source_email_id = Column(String(300), nullable=False, index=True)
    source_email_received_at = Column(DateTime, nullable=True)
    sender_email = Column(String(255), nullable=True)
    attachment_filename = Column(String(255), nullable=False)

    vendor_id = Column(String(100), nullable=True)       # BC vendor GUID, once matched
    vendor_number = Column(String(40), nullable=True, index=True)
    vendor_name_extracted = Column(String(255), nullable=True)  # what Claude read off the PDF
    vendor_invoice_number = Column(String(100), nullable=True, index=True)
    invoice_date = Column(Date, nullable=True)
    due_date = Column(Date, nullable=True)
    total_amount = Column(Numeric(14, 2), nullable=True)
    currency_code = Column(String(10), nullable=True)

    extracted_json = Column(JSON, nullable=True)   # full structured extraction from Claude

    match_type = Column(String(20), nullable=True)          # po | gl | unmatched
    matched_po_number = Column(String(40), nullable=True)
    gl_account_suggested = Column(String(40), nullable=True)
    gl_confidence = Column(String(20), nullable=True)        # high | low | none
    review_flags = Column(JSON, nullable=True)  # e.g. ["vendor_unmatched","po_amount_mismatch"]

    status = Column(String(20), nullable=False, default="pending", index=True)
    # pending | created | duplicate_skipped | error

    bc_invoice_id = Column(String(100), nullable=True)
    bc_invoice_number = Column(String(40), nullable=True)
    error_message = Column(Text, nullable=True)

    reviewed_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("source_email_id", "attachment_filename", name="uq_incoming_invoice_source"),
    )

    def __repr__(self):
        return (
            f"<IncomingInvoice(id={self.id}, vendor='{self.vendor_number}', "
            f"status='{self.status}', bc_invoice='{self.bc_invoice_number}')>"
        )


class VendorOrderAck(Base):
    """Latest Upwardor (UPW) order acknowledgement for one vendor order number.

    One row per (vendor_no, vendor_order_no). A revised confirmation updates
    that row in place (latest email wins). Idempotency for a mailbox
    attachment lives on VendorOrderAckSource — the ack row's
    source_email_id / attachment_filename are the latest source only, so
    they cannot also be the unique intake key.

    status: confirmed | revised | cancelled | pending | error
    pending = parsed an order number but no our PO number (held for review).
    our_po_number is normalized (PO-000956, or PO-000960(2) for a split).
    A split suffix must not be written onto the primary PO's Vendor Order No.
    """

    __tablename__ = "vendor_order_acks"

    id = Column(Integer, primary_key=True, index=True)

    source_email_id = Column(String(300), nullable=False, index=True)
    attachment_filename = Column(String(255), nullable=False)
    mailbox = Column(String(255), nullable=True)
    sender_email = Column(String(255), nullable=True)

    vendor_no = Column(String(20), nullable=False, default="UPW", index=True)
    vendor_order_no = Column(String(40), nullable=False, index=True)
    our_po_number = Column(String(40), nullable=True, index=True)
    our_so_numbers = Column(JSON, nullable=True)

    status = Column(String(20), nullable=False, default="pending", index=True)
    completion_date = Column(Date, nullable=True)
    received_at = Column(DateTime, nullable=True)
    parsed_json = Column(JSON, nullable=True)

    bc_po_id = Column(String(100), nullable=True)
    bc_write_status = Column(String(20), nullable=True)  # written | failed | skipped | dry_run
    bc_write_error = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("vendor_no", "vendor_order_no", name="uq_vendor_order_ack_vendor_order"),
    )

    def __repr__(self):
        return (
            f"<VendorOrderAck(id={self.id}, vendor_order_no='{self.vendor_order_no}', "
            f"po='{self.our_po_number}', status='{self.status}')>"
        )


class VendorOrderAckSource(Base):
    """One processed mailbox attachment. Unique on email id + filename so a
    poll over the same lookback window never parses the PDF twice."""

    __tablename__ = "vendor_order_ack_sources"

    id = Column(Integer, primary_key=True, index=True)
    source_email_id = Column(String(300), nullable=False)
    attachment_filename = Column(String(255), nullable=False)
    mailbox = Column(String(255), nullable=True)
    outcome = Column(String(20), nullable=False, default="parsed")  # parsed | skipped | error
    detail = Column(Text, nullable=True)
    ack_id = Column(Integer, ForeignKey("vendor_order_acks.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "source_email_id", "attachment_filename", name="uq_vendor_order_ack_source"
        ),
    )

    def __repr__(self):
        return (
            f"<VendorOrderAckSource(email='{self.source_email_id}', "
            f"file='{self.attachment_filename}', outcome='{self.outcome}')>"
        )


class StaffServiceKey(Base):
    """Long-lived key for the staff API (automation jobs).

    Plaintext is shown once at creation. The database stores a bcrypt hash
    and the first 12 characters (``key_prefix``) so Settings can label a key
    without keeping the secret. Revoking sets ``status`` and ``revoked_at``;
    the next request is rejected. ``expires_at`` is optional.
    """

    __tablename__ = "staff_service_keys"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    key_prefix = Column(String(12), nullable=False, index=True)
    key_hash = Column(String(255), nullable=False)
    # JSON list of scope names, e.g. ["orders:read", "purchasing:read"].
    # Missing a scope means that route is denied.
    scopes = Column(JSON, nullable=False)
    status = Column(String(20), nullable=False, default="active", index=True)
    created_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_used_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    revoked_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    creator = relationship("User", foreign_keys=[created_by_user_id])
    revoker = relationship("User", foreign_keys=[revoked_by_user_id])

    def __repr__(self):
        return (
            f"<StaffServiceKey(id={self.id}, name='{self.name}', "
            f"prefix='{self.key_prefix}', status='{self.status}')>"
        )


class StaffServiceKeyAudit(Base):
    """One row per staff-service-key request: who (key name), where, when.

    ``decision`` is ``allowed`` when the key was accepted, or
    ``denied`` / ``revoked`` / ``expired`` / ``invalid`` when it was not.
    ``status_code`` is the HTTP status the caller actually received.
    The key secret is never stored here.
    """

    __tablename__ = "staff_service_key_audit"

    id = Column(Integer, primary_key=True, index=True)
    key_id = Column(
        Integer, ForeignKey("staff_service_keys.id", ondelete="SET NULL"), nullable=True, index=True
    )
    key_name = Column(String(200), nullable=True)
    key_prefix = Column(String(12), nullable=True)
    method = Column(String(10), nullable=False)
    path = Column(String(300), nullable=False)
    decision = Column(String(20), nullable=False)
    status_code = Column(Integer, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    def __repr__(self):
        return (
            f"<StaffServiceKeyAudit({self.key_name} {self.method} {self.path} "
            f"{self.decision} {self.status_code})>"
        )


class KpiSnapshot(Base):
    """One saved KPI dashboard for a calendar month.

    The open month is replaced each night (month to date). A finished month
    is stored once and left alone until an admin recalculates it.
    ``payload`` is the dashboard the page reads. ``trace`` is the document
    list used to check the figures against Business Central.
    """

    __tablename__ = "kpi_snapshots"

    id = Column(Integer, primary_key=True)
    month_key = Column(String(7), nullable=False, unique=True, index=True)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    frozen = Column(Boolean, nullable=False, default=False)
    status = Column(String(20), nullable=False, default="missing")
    generated_at = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)
    payload = Column(JSON, nullable=True)
    trace = Column(JSON, nullable=True)

    def __repr__(self):
        return f"<KpiSnapshot({self.month_key} {self.status} frozen={self.frozen})>"


# ============================================================================
# INTERNAL OPS TRACKER
# One row per open sales order, portal-owned fields BC does not store,
# and an audit row for every change. Mail never leaves this database
# until someone approves it in the portal.
# ============================================================================


class OpsTrackerMeta(Base):
    """Singleton (id=1) for the last Business Central pull and mailbox state."""

    __tablename__ = "ops_tracker_meta"

    id = Column(Integer, primary_key=True)
    last_sync_at = Column(DateTime, nullable=True)
    last_sync_error = Column(Text, nullable=True)
    mail_available = Column(Boolean, nullable=False, default=False)
    mail_reason = Column(Text, nullable=True)
    last_mail_check_at = Column(DateTime, nullable=True)
    vendors_json = Column(JSON, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class OpsTrackedOrder(Base):
    """Portal record for one sales order. BC fields refresh; hand-set fields stay."""

    __tablename__ = "ops_tracked_orders"

    id = Column(Integer, primary_key=True, index=True)
    so_number = Column(String(50), nullable=False, unique=True, index=True)
    bc_order_id = Column(String(100), nullable=True)
    customer_number = Column(String(50), nullable=True, index=True)
    customer_name = Column(String(255), nullable=True)
    customer_email = Column(String(255), nullable=True)
    external_document_number = Column(String(100), nullable=True)
    order_date = Column(Date, nullable=True)
    po_date = Column(Date, nullable=True)
    bc_status = Column(String(40), nullable=True)
    fulfillment = Column(String(40), nullable=False, default="Buy Complete")
    upwardor_po_number = Column(String(200), nullable=True)
    order_status = Column(String(40), nullable=False, default="Waiting to Order")
    expected_receipt = Column(Date, nullable=True)
    expected_receipt_locked = Column(Boolean, nullable=False, default=False)
    supplier_expected = Column(Date, nullable=True)
    customer_update_baseline = Column(Date, nullable=True)
    updates_baselined = Column(Boolean, nullable=False, default=False)
    # BC requestedDeliveryDate. The date the customer was given.
    promised_date = Column(Date, nullable=True)
    # BC shipmentDate on the order, or the earliest line shipment date.
    shipment_date = Column(Date, nullable=True)
    operators = Column(String(40), nullable=False, default="")
    window_kits = Column(String(40), nullable=False, default="")
    emergency_build = Column(String(40), nullable=False, default="")
    shipping_status = Column(String(40), nullable=False, default="Not Ready")
    notes = Column(Text, nullable=True)
    fully_shipped = Column(Boolean, nullable=False, default=False)
    bc_open = Column(Boolean, nullable=False, default=True, index=True)
    po_links_json = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    lines = relationship(
        "OpsTrackedLine",
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="OpsTrackedLine.bc_line_no",
    )

    def __repr__(self):
        return f"<OpsTrackedOrder({self.so_number} {self.order_status})>"


class OpsTrackedLine(Base):
    """One sales-order line, with the sourcing BC does not keep."""

    __tablename__ = "ops_tracked_lines"
    __table_args__ = (
        UniqueConstraint("so_number", "bc_line_no", name="uq_ops_tracked_line"),
    )

    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(Integer, ForeignKey("ops_tracked_orders.id", ondelete="CASCADE"), nullable=False, index=True)
    so_number = Column(String(50), nullable=False, index=True)
    bc_line_no = Column(Integer, nullable=False)
    item_no = Column(String(100), nullable=True)
    description = Column(Text, nullable=True)
    quantity = Column(Float, nullable=False, default=0)
    quantity_shipped = Column(Float, nullable=False, default=0)
    line_type = Column(String(20), nullable=True)
    source_code = Column(String(40), nullable=False, default="UPW")
    source_label = Column(String(120), nullable=False, default="Upwardor")
    source_locked = Column(Boolean, nullable=False, default=False)
    linked_po_number = Column(String(40), nullable=True, index=True)
    po_locked = Column(Boolean, nullable=False, default=False)
    ack_status = Column(String(20), nullable=False, default="none")
    ack_locked = Column(Boolean, nullable=False, default=False)
    expected_date = Column(Date, nullable=True)
    expected_date_locked = Column(Boolean, nullable=False, default=False)
    supplier_expected = Column(Date, nullable=True)
    notes = Column(Text, nullable=True)
    missing_flag = Column(Boolean, nullable=False, default=False)
    missing_detail = Column(Text, nullable=True)
    stock_qty = Column(Float, nullable=True)
    stock_location = Column(String(80), nullable=True)
    stock_source = Column(String(40), nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    order = relationship("OpsTrackedOrder", back_populates="lines")

    def __repr__(self):
        return f"<OpsTrackedLine({self.so_number} {self.item_no} {self.source_code})>"


class OpsTrackedPo(Base):
    """One purchase order the tracker is watching, including hand-written notes."""

    __tablename__ = "ops_tracked_pos"

    id = Column(Integer, primary_key=True, index=True)
    po_number = Column(String(40), nullable=False, unique=True, index=True)
    vendor_number = Column(String(40), nullable=True, index=True)
    vendor_name = Column(String(255), nullable=True)
    vendor_email = Column(String(255), nullable=True)
    vendor_email_locked = Column(Boolean, nullable=False, default=False)
    status = Column(String(40), nullable=True)
    order_date = Column(Date, nullable=True)
    expected_date = Column(Date, nullable=True)
    receipt_date = Column(Date, nullable=True)
    vendor_order_no = Column(String(40), nullable=True)
    ack_status = Column(String(20), nullable=False, default="none")
    ack_received_at = Column(DateTime, nullable=True)
    so_numbers_json = Column(JSON, nullable=True)
    fully_received = Column(Boolean, nullable=False, default=False)
    bc_open = Column(Boolean, nullable=False, default=True)
    notes = Column(Text, nullable=True)
    # drafted | waiting_ack | acknowledged | shipped | received | issue
    lifecycle = Column(String(30), nullable=False, default="drafted", index=True)
    lifecycle_locked = Column(Boolean, nullable=False, default=False)
    sent_at = Column(DateTime, nullable=True)
    sent_source = Column(String(20), nullable=True)
    ack_confidence = Column(String(20), nullable=True)
    ack_needs_review = Column(Boolean, nullable=False, default=False)
    ack_extracted_json = Column(JSON, nullable=True)
    missing_summary = Column(Text, nullable=True)
    # Missing-ack chase stays hidden until this date. Set from the to-do list.
    ack_snooze_until = Column(Date, nullable=True)
    # Supplier mail status. Business Central sync does not overwrite these.
    supplier_status = Column(String(40), nullable=True)
    supplier_promised_date = Column(Date, nullable=True)
    source_email_url = Column(String(500), nullable=True)
    supplier_status_at = Column(DateTime, nullable=True)
    freight_booked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<OpsTrackedPo({self.po_number} {self.lifecycle})>"


class OpsFieldAudit(Base):
    """Who changed a tracker field, and the value before and after."""

    __tablename__ = "ops_field_audit"

    id = Column(Integer, primary_key=True, index=True)
    entity_type = Column(String(20), nullable=False, index=True)
    entity_key = Column(String(80), nullable=False, index=True)
    field_name = Column(String(60), nullable=False)
    old_value = Column(Text, nullable=True)
    new_value = Column(Text, nullable=True)
    actor_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor_email = Column(String(255), nullable=True)
    source = Column(String(20), nullable=False, default="portal")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    def __repr__(self):
        return f"<OpsFieldAudit({self.entity_key} {self.field_name})>"


class OpsActionItem(Base):
    """A to-do. Auto items close when the underlying gap is gone.

    Scheduled follow-ups (auto_managed=False) stay open until someone
    marks them done, even if the order later looks fine.
    """

    __tablename__ = "ops_action_items"

    id = Column(Integer, primary_key=True, index=True)
    kind = Column(String(40), nullable=False, index=True)
    auto_key = Column(String(160), nullable=True, unique=True, index=True)
    auto_managed = Column(Boolean, nullable=False, default=True)
    title = Column(String(300), nullable=False)
    detail = Column(Text, nullable=True)
    so_number = Column(String(50), nullable=True, index=True)
    po_number = Column(String(40), nullable=True, index=True)
    line_id = Column(Integer, nullable=True)
    due_at = Column(DateTime, nullable=True, index=True)
    status = Column(String(20), nullable=False, default="open", index=True)
    source_ref = Column(String(300), nullable=True)
    payload_json = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    closed_at = Column(DateTime, nullable=True)
    closed_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    def __repr__(self):
        return f"<OpsActionItem({self.kind} {self.status} {self.title})>"


class OpsOutboundMessage(Base):
    """An email waiting for an approval click. status stays pending until then."""

    __tablename__ = "ops_outbound_messages"

    id = Column(Integer, primary_key=True, index=True)
    kind = Column(String(40), nullable=False, index=True)
    status = Column(String(20), nullable=False, default="pending", index=True)
    dedupe_key = Column(String(160), nullable=False, index=True)
    to_email = Column(String(255), nullable=True)
    subject = Column(String(300), nullable=False)
    body_text = Column(Text, nullable=False)
    so_number = Column(String(50), nullable=True, index=True)
    po_number = Column(String(40), nullable=True, index=True)
    context_json = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    approved_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    sent_at = Column(DateTime, nullable=True)
    rejected_at = Column(DateTime, nullable=True)
    send_error = Column(Text, nullable=True)

    def __repr__(self):
        return f"<OpsOutboundMessage({self.kind} {self.status} {self.dedupe_key})>"


class OpsActivity(Base):
    """Timestamped note or system event on a sales order and/or purchase order.

    Business Central still owns the documents. This table is the portal's
    record of what someone wrote down and what the tracker already observed
    (a PO showing up, an acknowledgement, a date move, a reminder).
    ``dedupe_key`` stops a refresh from writing the same system event twice.
    A note can carry ``follow_up_on``, which also opens an ops follow-up.
    """

    __tablename__ = "ops_activity"

    id = Column(Integer, primary_key=True, index=True)
    so_number = Column(String(50), nullable=True, index=True)
    po_number = Column(String(40), nullable=True, index=True)
    vendor_number = Column(String(40), nullable=True)
    vendor_name = Column(String(255), nullable=True)
    event_type = Column(String(40), nullable=False, index=True)
    body = Column(Text, nullable=False)
    dedupe_key = Column(String(200), nullable=True, unique=True)
    follow_up_on = Column(Date, nullable=True)
    action_id = Column(Integer, ForeignKey("ops_action_items.id", ondelete="SET NULL"), nullable=True)
    actor_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor_email = Column(String(255), nullable=True)
    direction = Column(String(20), nullable=True)
    web_link = Column(String(500), nullable=True)
    message_id = Column(String(300), nullable=True)
    needs_review = Column(Boolean, nullable=False, default=False)
    confidence = Column(String(20), nullable=True)
    extracted_json = Column(JSON, nullable=True)
    attachment_name = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    def __repr__(self):
        return f"<OpsActivity({self.event_type} {self.so_number} {self.po_number})>"


class UpwardorReconRun(Base):
    """One weekly match of Upwardor's open-order list against our POs.

    The file itself is not kept. `exceptions_json` is the report, so last
    week's run can be compared with this week's without the spreadsheet.
    """

    __tablename__ = "upwardor_recon_runs"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    created_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by_email = Column(String(255), nullable=True)
    source = Column(String(20), nullable=False, default="paste")
    filename = Column(String(255), nullable=True)
    column_map_json = Column(JSON, nullable=True)
    row_count = Column(Integer, nullable=False, default=0)
    exceptions_json = Column(JSON, nullable=True)
    summary_json = Column(JSON, nullable=True)
    comparison_json = Column(JSON, nullable=True)
    previous_run_id = Column(Integer, ForeignKey("upwardor_recon_runs.id", ondelete="SET NULL"), nullable=True)

    def __repr__(self):
        return f"<UpwardorReconRun(id={self.id} rows={self.row_count})>"


class ShopTvKioskToken(Base):
    """Read-only token for the shop TV board.

    A cast URL cannot safely hold a staff login: that login can change
    quotes, orders, and settings. This token is a separate secret, hashed
    at rest, accepted only by the board read, and revoked from Settings.
    The plaintext is shown once. ``scope`` stays ``shop_tv:read``.
    """

    __tablename__ = "shop_tv_kiosk_tokens"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    key_prefix = Column(String(12), nullable=False, index=True)
    key_hash = Column(String(64), nullable=False)
    scope = Column(String(40), nullable=False, default="shop_tv:read")
    status = Column(String(20), nullable=False, default="active", index=True)
    created_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_used_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    revoked_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    def __repr__(self):
        return (
            f"<ShopTvKioskToken(id={self.id}, name='{self.name}', "
            f"prefix='{self.key_prefix}', status='{self.status}')>"
        )


class IncomingShipmentNotice(Base):
    """Portal overlay for one open purchase order. Never written back to BC."""

    __tablename__ = "incoming_shipment_notices"

    id = Column(Integer, primary_key=True, index=True)
    our_po_number = Column(String(40), nullable=False, unique=True, index=True)
    supplier_order_no = Column(String(40), nullable=True)
    carrier = Column(String(80), nullable=True)
    tracking = Column(String(80), nullable=True)
    eta = Column(Date, nullable=True)
    status = Column(String(20), nullable=False, default="expected")
    confidence = Column(String(20), nullable=False, default="high")
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<IncomingShipmentNotice({self.our_po_number} {self.status})>"


class SupplierOrderMap(Base):
    """Supplier order number to our PO and sales orders. Future emails match here."""

    __tablename__ = "supplier_order_maps"
    __table_args__ = (
        UniqueConstraint("supplier_key", "supplier_order_no", name="uq_supplier_order_map"),
    )

    id = Column(Integer, primary_key=True, index=True)
    supplier_key = Column(String(40), nullable=False, index=True)
    supplier_order_no = Column(String(40), nullable=False, index=True)
    our_po_number = Column(String(40), nullable=False, index=True)
    sales_orders_json = Column(JSON, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<SupplierOrderMap({self.supplier_key} {self.supplier_order_no} {self.our_po_number})>"


class IncomingEmailReview(Base):
    """A shipping email the matcher would not apply on its own."""

    __tablename__ = "incoming_email_reviews"

    id = Column(Integer, primary_key=True, index=True)
    status = Column(String(20), nullable=False, default="pending", index=True)
    sender = Column(String(255), nullable=True)
    subject = Column(String(300), nullable=True)
    extracted_json = Column(JSON, nullable=True)
    reason = Column(Text, nullable=True)
    confidence = Column(String(20), nullable=False, default="low")
    proposed_po = Column(String(40), nullable=True)
    message_id = Column(String(400), nullable=True, unique=True, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    def __repr__(self):
        return f"<IncomingEmailReview({self.id} {self.status})>"


class IncomingMailSeen(Base):
    """A Graph message the shipping poll has already handled."""

    __tablename__ = "incoming_mail_seen"

    id = Column(Integer, primary_key=True, index=True)
    message_id = Column(String(400), nullable=False, unique=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<IncomingMailSeen({self.message_id})>"


class SupplierConfirmation(Base):
    """A supplier order confirmation matched to one Open Distribution PO.

    One row per vendor + supplier order number + our PO. A later email
    updates the expected receipt date. The supplier's own order number
    (Upwardor S-ORD, Elton sales order) stays here. Business Central is
    only patched on the purchase-order line expected receipt date, and
    only when that write is turned on.
    """

    __tablename__ = "supplier_confirmations"

    id = Column(Integer, primary_key=True, index=True)
    dedupe_key = Column(String(200), nullable=False, unique=True, index=True)
    vendor_key = Column(String(40), nullable=False, index=True)
    supplier_order_no = Column(String(60), nullable=True, index=True)
    our_po_number = Column(String(40), nullable=True, index=True)
    our_so_numbers = Column(JSON, nullable=True)
    expected_receipt_date = Column(Date, nullable=True)
    source = Column(String(40), nullable=False, default="acknowledgement")
    source_email_id = Column(String(300), nullable=True, index=True)
    sender_email = Column(String(255), nullable=True)
    subject = Column(String(300), nullable=True)
    status = Column(String(20), nullable=False, default="stored", index=True)
    # acknowledged | queued_for_picking | ready_for_pickup | shipped
    mail_status = Column(String(40), nullable=True)
    source_web_link = Column(String(500), nullable=True)
    status_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return (
            f"<SupplierConfirmation({self.our_po_number} {self.supplier_order_no} "
            f"{self.expected_receipt_date})>"
        )


class SupplierConfirmationSource(Base):
    """One processed mailbox message or attachment. The same file is not applied twice."""

    __tablename__ = "supplier_confirmation_sources"

    id = Column(Integer, primary_key=True, index=True)
    source_email_id = Column(String(300), nullable=False)
    attachment_filename = Column(String(255), nullable=False)
    mailbox = Column(String(255), nullable=True)
    outcome = Column(String(20), nullable=False, default="parsed")
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint(
            "source_email_id", "attachment_filename",
            name="uq_supplier_confirmation_source",
        ),
    )


class SupplierDateChange(Base):
    """Every expected-receipt-date decision for a purchase order.

    ``bc_status`` is held (stored, Business Central not patched), written,
    unchanged, failed, or skipped. The row is the audit log.
    """

    __tablename__ = "supplier_date_changes"

    id = Column(Integer, primary_key=True, index=True)
    po_number = Column(String(40), nullable=False, index=True)
    supplier_order_no = Column(String(60), nullable=True)
    previous_date = Column(Date, nullable=True)
    new_date = Column(Date, nullable=True)
    bc_status = Column(String(20), nullable=False, index=True)
    bc_error = Column(Text, nullable=True)
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    def __repr__(self):
        return f"<SupplierDateChange({self.po_number} {self.bc_status} {self.new_date})>"


class SupplierBcChange(Base):
    """A Business Central field change waiting for an approval click.

    The mailbox poll stores the suggestion and does not call Business
    Central. Approving one row writes that one field. Rejecting writes
    nothing. The same proposal is not queued twice.
    """

    __tablename__ = "supplier_bc_changes"

    id = Column(Integer, primary_key=True, index=True)
    dedupe_key = Column(String(220), nullable=False, unique=True, index=True)
    po_number = Column(String(40), nullable=False, index=True)
    field_name = Column(String(40), nullable=False)
    current_value = Column(String(80), nullable=True)
    proposed_value = Column(String(80), nullable=False)
    supplier_order_no = Column(String(60), nullable=True)
    source_email_id = Column(String(300), nullable=True)
    source_web_link = Column(String(500), nullable=True)
    subject = Column(String(300), nullable=True)
    status = Column(String(20), nullable=False, default="pending", index=True)
    bc_error = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    approved_at = Column(DateTime, nullable=True)
    approved_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    def __repr__(self):
        return f"<SupplierBcChange({self.po_number} {self.field_name} {self.status})>"


class PackingSlip(Base):
    """A packing slip generated when a sales shipment is posted.

    Status stays ``draft`` until someone approves it, unless
    PACKING_SLIP_AUTO_SEND is on. The PDF is the copy that goes in the box.
    """

    __tablename__ = "packing_slips"

    id = Column(Integer, primary_key=True, index=True)
    shipment_id = Column(String(100), nullable=True)
    shipment_number = Column(String(40), nullable=False, unique=True, index=True)
    so_number = Column(String(40), nullable=True, index=True)
    customer_name = Column(String(255), nullable=True)
    customer_po = Column(String(80), nullable=True)
    customer_email = Column(String(255), nullable=True)
    posting_date = Column(Date, nullable=True)
    status = Column(String(20), nullable=False, default="draft", index=True)
    pdf_bytes = Column(LargeBinary, nullable=True)
    line_count = Column(Integer, nullable=False, default=0)
    backorder_count = Column(Integer, nullable=False, default=0)
    send_error = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    sent_at = Column(DateTime, nullable=True)

    def __repr__(self):
        return f"<PackingSlip({self.shipment_number} {self.status})>"


class OrderBoardOrder(Base):
    """Last synced Business Central sales order. The board reads this, not BC.

    Sync updates the Business Central columns. Stock and notes live on
    ``order_board_overrides`` and are not columns here, so a sync cannot
    overwrite them.
    """

    __tablename__ = "order_board_orders"

    id = Column(Integer, primary_key=True, index=True)
    so_number = Column(String(40), nullable=False, unique=True, index=True)
    bc_id = Column(String(80), nullable=True)
    in_bc = Column(Boolean, nullable=False, default=True, index=True)
    order_date = Column(Date, nullable=True)
    customer_name = Column(String(255), nullable=True)
    customer_number = Column(String(40), nullable=True)
    customer_po = Column(String(80), nullable=True)
    amount = Column(Float, nullable=True)
    requested_date = Column(Date, nullable=True)
    promised_date = Column(Date, nullable=True)
    shipped_status = Column(String(40), nullable=False, default="Not shipped")
    credit = Column(Boolean, nullable=False, default=False)
    work_description = Column(Text, nullable=True)
    ack_override = Column(String(80), nullable=True)
    ack_on_override = Column(Date, nullable=True)
    expected_override = Column(Date, nullable=True)
    synced_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<OrderBoardOrder({self.so_number} in_bc={self.in_bc})>"


class OrderBoardPoLink(Base):
    """One sales-order to purchase-order link, including mail evidence.

    ``origin`` is sync or manual. ``ignored`` is a staff choice. A sync
    never deletes a manual link, never clears ``ignored``, and never
    turns an ignored link back on.
    """

    __tablename__ = "order_board_po_links"
    __table_args__ = (
        UniqueConstraint("so_number", "po_number", name="uq_order_board_po_link"),
    )

    id = Column(Integer, primary_key=True, index=True)
    so_number = Column(String(40), nullable=False, index=True)
    po_number = Column(String(40), nullable=False, index=True)
    vendor_name = Column(String(255), nullable=True)
    vendor_number = Column(String(40), nullable=True)
    origin = Column(String(20), nullable=False, default="sync")
    ignored = Column(Boolean, nullable=False, default=False)
    po_status = Column(String(40), nullable=True)
    po_order_date = Column(Date, nullable=True)
    po_sent = Column(Boolean, nullable=False, default=False)
    po_sent_on = Column(Date, nullable=True)
    # Staff sent date from the Excel board. Sync does not replace it.
    sent_on_locked = Column(Boolean, nullable=False, default=False)
    email_sent_at = Column(DateTime, nullable=True)
    # When the Sent Items search for this PO last ran. Stops a repeat every sync.
    sent_search_at = Column(DateTime, nullable=True)
    note = Column(Text, nullable=True)
    vendor_ack = Column(String(80), nullable=True)
    vendor_ack_on = Column(Date, nullable=True)
    ack_override = Column(String(80), nullable=True)
    ack_on_override = Column(Date, nullable=True)
    expected_on = Column(Date, nullable=True)
    expected_source = Column(String(20), nullable=True)
    expected_override = Column(Date, nullable=True)
    packing_slip = Column(String(120), nullable=True)
    packing_slip_in = Column(Boolean, nullable=False, default=False)
    received_status = Column(String(40), nullable=False, default="Not received")
    upwardor = Column(Boolean, nullable=False, default=False)
    # Staff exclusion from the ack reminder. ``on_hold`` or ``no_ack``.
    ack_hold = Column(String(20), nullable=True)
    # Guardian 3PL stock in Redcliff. The reminder asks them to confirm, not ship.
    tpl_stock = Column(Boolean, nullable=False, default=False)
    item_summary = Column(String(160), nullable=True)
    ack_source = Column(String(32), nullable=True)
    shipped_on = Column(Date, nullable=True)
    comms_search_at = Column(DateTime, nullable=True)
    # Vendor reported the order complete and waiting to ship to our warehouse.
    vendor_ready_on = Column(Date, nullable=True)
    # Mailbox id of the acknowledgement that set vendor_ack, when we have it.
    ack_message_id = Column(String(220), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<OrderBoardPoLink({self.so_number} {self.po_number} {self.origin})>"


class OrderBoardAckReminder(Base):
    """One purchase order included in a vendor acknowledgement reminder.

    A real send (``dry_run`` false) is the 48-hour clock. A dry run is
    only a log of what the job would have sent while the flag is off.
    """

    __tablename__ = "order_board_ack_reminders"

    id = Column(Integer, primary_key=True, index=True)
    po_number = Column(String(40), nullable=False, index=True)
    vendor_key = Column(String(40), nullable=True)
    vendor_name = Column(String(255), nullable=True)
    recipients = Column(Text, nullable=True)
    subject = Column(String(200), nullable=True)
    sent_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    dry_run = Column(Boolean, nullable=False, default=True)


class OrderBoardCommunication(Base):
    """One vendor email about a purchase order, inbound or outbound.

    ``web_link`` opens the message in Outlook. ``attachment_refs`` points
    at the Graph attachment when the file itself is not copied into the portal.
    """

    __tablename__ = "order_board_communications"
    __table_args__ = (
        UniqueConstraint(
            "message_id", "po_number", "so_number",
            name="uq_order_board_communication",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    po_number = Column(String(40), nullable=False, index=True)
    so_number = Column(String(40), nullable=False, default="", index=True)
    direction = Column(String(12), nullable=False)
    occurred_at = Column(DateTime, nullable=True, index=True)
    from_address = Column(String(255), nullable=True)
    to_addresses = Column(Text, nullable=True)
    subject = Column(String(300), nullable=True)
    snippet = Column(Text, nullable=True)
    message_id = Column(String(220), nullable=False)
    web_link = Column(Text, nullable=True)
    attachment_names = Column(Text, nullable=True)
    attachment_refs = Column(Text, nullable=True)
    kind = Column(String(32), nullable=False, default="other")
    vendor_key = Column(String(40), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class OrderBoardPoNote(Base):
    """Excel note for a purchase order, even before a sales-order link exists.

    Sync copies these onto a link and does not clear them. ``sent_on`` is a
    staff date. ``ack`` is stored as the link's acknowledgement override.
    """

    __tablename__ = "order_board_po_notes"

    id = Column(Integer, primary_key=True, index=True)
    po_number = Column(String(40), nullable=False, unique=True, index=True)
    note = Column(Text, nullable=True)
    sent = Column(Boolean, nullable=False, default=False)
    sent_on = Column(Date, nullable=True)
    ack = Column(String(120), nullable=True)
    colour = Column(String(20), nullable=True)
    status = Column(String(80), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class OrderBoardIgnoredPo(Base):
    """A purchase order that must not appear on any sales order.

    Staff import this list. Sync reads it and does not link the purchase
    order from purchase-order text, Your Reference, or Work Description.
    """

    __tablename__ = "order_board_ignored_pos"

    id = Column(Integer, primary_key=True, index=True)
    po_number = Column(String(40), nullable=False, unique=True, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class OrderBoardSyncRun(Base):
    """One order-board sync. Success and failure are both kept."""

    __tablename__ = "order_board_sync_runs"

    id = Column(Integer, primary_key=True, index=True)
    started_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    finished_at = Column(DateTime, nullable=True)
    status = Column(String(20), nullable=False, default="running", index=True)
    error = Column(Text, nullable=True)
    summary_json = Column(JSON, nullable=True)

    def __repr__(self):
        return f"<OrderBoardSyncRun({self.id} {self.status})>"


class OrderBoardOverride(Base):
    """Portal-only stock mark and note for one sales order.

    Business Central is not updated. ``stock`` is none, partial, or full.
    Partial means part of the order is in stock and the note says what
    still has to be purchased (tracks on SO-001410). Full is the Excel
    board's pulled-from-stock mark.
    """

    __tablename__ = "order_board_overrides"

    id = Column(Integer, primary_key=True, index=True)
    so_number = Column(String(40), nullable=False, unique=True, index=True)
    stock = Column(String(20), nullable=False, default="none")
    note = Column(Text, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    def __repr__(self):
        return f"<OrderBoardOverride({self.so_number} {self.stock})>"


class OrderBoardKioskToken(Base):
    """Read-only token for the office order-board TV.

    A cast URL cannot safely hold a staff login. This token is a separate
    secret, hashed at rest, accepted only by the board read, and revoked
    from the order board. It does not expire, so the TV stays signed in.
    The plaintext is shown once. ``scope`` stays ``order_board:read``.
    """

    __tablename__ = "order_board_kiosk_tokens"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    key_prefix = Column(String(12), nullable=False, index=True)
    key_hash = Column(String(64), nullable=False)
    scope = Column(String(40), nullable=False, default="order_board:read")
    status = Column(String(20), nullable=False, default="active", index=True)
    created_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_used_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    revoked_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    def __repr__(self):
        return (
            f"<OrderBoardKioskToken(id={self.id}, name='{self.name}', "
            f"prefix='{self.key_prefix}', status='{self.status}')>"
        )


class GuardianSku(Base):
    """One Guardian product that can sit as 3PL stock in Redcliff.

    The catalog is seeded from Business Central Guardian items and stays
    editable: staff can add, change, or archive a SKU that is not in BC.
    On-hand on this row is never stored here. Guardian-owned quantity
    comes from the ledger. OD-owned quantity is a live BC read.
    """

    __tablename__ = "guardian_skus"

    id = Column(Integer, primary_key=True, index=True)
    sku = Column(String(80), nullable=False, unique=True, index=True)
    bc_item_number = Column(String(80), nullable=True, index=True)
    description = Column(String(255), nullable=False, default="")
    category = Column(String(40), nullable=False, default="Accessory")
    unit_of_measure = Column(String(20), nullable=False, default="EA")
    track_serials = Column(Boolean, nullable=False, default=False)
    reorder_threshold = Column(Integer, nullable=False, default=0)
    active = Column(Boolean, nullable=False, default=True, index=True)
    archived = Column(Boolean, nullable=False, default=False, index=True)
    source = Column(String(20), nullable=False, default="manual")
    staff_edited = Column(Boolean, nullable=False, default=False)
    last_bc_sync_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<GuardianSku({self.sku})>"


class GuardianLedgerEntry(Base):
    """Append-only Guardian-owned 3PL stock movement.

    On-hand is the sum of ``quantity_delta`` and is Guardian-owned stock
    only. OD-owned Business Central stock is never written here.
    ``od_purchase_from_3pl`` is the ownership transfer: Guardian 3PL
    quantity goes down, and the row records the OD PO that took it.
    Rows are never updated or deleted. ``idempotency_key`` stops an inbox
    watcher from posting the same receive or shipment twice.
    """

    __tablename__ = "guardian_ledger_entries"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_guardian_ledger_idempotency"),
        Index("ix_guardian_ledger_sku_event", "sku_id", "event_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    sku_id = Column(Integer, ForeignKey("guardian_skus.id"), nullable=False, index=True)
    movement_type = Column(String(40), nullable=False, index=True)
    quantity_delta = Column(Integer, nullable=False)
    event_date = Column(Date, nullable=False, index=True)
    guardian_so = Column(String(80), nullable=True, index=True)
    od_po = Column(String(80), nullable=True, index=True)
    container_ref = Column(String(80), nullable=True, index=True)
    tracking_or_bol = Column(String(120), nullable=True)
    customer_name = Column(String(255), nullable=True)
    serial_numbers = Column(JSON, nullable=True)
    idempotency_key = Column(String(160), nullable=True)
    notes = Column(Text, nullable=True)
    # Ownership at the time of the movement. Guardian 3PL on-hand only
    # counts rows whose from/to still leave stock in Guardian's name,
    # except transfers, which leave Guardian ownership.
    ownership_from = Column(String(20), nullable=False, default="guardian_3pl")
    ownership_to = Column(String(20), nullable=False, default="guardian_3pl")
    count_session_id = Column(
        Integer, ForeignKey("guardian_count_sessions.id", ondelete="SET NULL"), nullable=True
    )
    created_by = Column(String(255), nullable=True)
    created_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    sku = relationship("GuardianSku")

    def __repr__(self):
        return f"<GuardianLedgerEntry({self.movement_type} {self.quantity_delta})>"


class GuardianCountSession(Base):
    """One physical count of Guardian 3PL stock.

    Lines store the counted quantity. Posting writes adjustment ledger
    rows and then locks the session.
    """

    __tablename__ = "guardian_count_sessions"

    id = Column(Integer, primary_key=True, index=True)
    status = Column(String(20), nullable=False, default="open", index=True)
    notes = Column(Text, nullable=True)
    started_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    started_by = Column(String(255), nullable=True)
    started_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    posted_at = Column(DateTime, nullable=True)
    posted_by = Column(String(255), nullable=True)
    posted_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    lines = relationship("GuardianCountLine", back_populates="session")

    def __repr__(self):
        return f"<GuardianCountSession({self.id} {self.status})>"


class GuardianCountLine(Base):
    """Counted quantity for one SKU in a physical count session."""

    __tablename__ = "guardian_count_lines"
    __table_args__ = (
        UniqueConstraint("session_id", "sku_id", name="uq_guardian_count_line"),
    )

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(
        Integer, ForeignKey("guardian_count_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sku_id = Column(Integer, ForeignKey("guardian_skus.id"), nullable=False, index=True)
    counted_qty = Column(Integer, nullable=False)
    ledger_qty_at_save = Column(Integer, nullable=False, default=0)
    notes = Column(Text, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    session = relationship("GuardianCountSession", back_populates="lines")
    sku = relationship("GuardianSku")

    def __repr__(self):
        return f"<GuardianCountLine(session={self.session_id} sku={self.sku_id})>"


class GuardianKioskToken(Base):
    """Read-only token for the Guardian 3PL inventory TV.

    Same pattern as the order-board TV: hashed at rest, accepted only by
    the TV summary read, revoked from the inventory page.
    """

    __tablename__ = "guardian_kiosk_tokens"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    key_prefix = Column(String(12), nullable=False, index=True)
    key_hash = Column(String(64), nullable=False)
    scope = Column(String(40), nullable=False, default="guardian_inventory:read")
    status = Column(String(20), nullable=False, default="active", index=True)
    created_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_used_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    revoked_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    def __repr__(self):
        return (
            f"<GuardianKioskToken(id={self.id}, name='{self.name}', "
            f"prefix='{self.key_prefix}', status='{self.status}')>"
        )


class CustomerOrderStatus(Base):
    """Customer-facing stage for one sales order.

    Written by the hourly order-board sync. The customer portal reads this
    row instead of calling Business Central for tracking. ``detail`` is
    already redacted: no vendor names and no purchase-order numbers.
    ``delay_flagged`` is for staff review. Nothing here sends mail.
    """

    __tablename__ = "customer_order_status"

    so_number = Column(String(40), primary_key=True)
    bc_customer_id = Column(String(100), nullable=True, index=True)
    customer_number = Column(String(40), nullable=True, index=True)
    flow = Column(String(20), nullable=False, default="supplier")
    stage = Column(String(60), nullable=False, default="pending")
    stage_at = Column(DateTime, nullable=True)
    eta = Column(Date, nullable=True)
    detail = Column(JSON, nullable=True)
    delay_flagged = Column(Boolean, nullable=False, default=False)
    delay_reason = Column(String(240), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<CustomerOrderStatus({self.so_number} {self.flow} {self.stage})>"


class CustomerOrderEvent(Base):
    """Append-only customer timeline. Each stage is stored once per sales order."""

    __tablename__ = "customer_order_events"
    __table_args__ = (
        UniqueConstraint("so_number", "stage", name="uq_customer_order_event_stage"),
    )

    id = Column(Integer, primary_key=True, index=True)
    so_number = Column(String(40), nullable=False, index=True)
    stage = Column(String(60), nullable=False)
    occurred_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    source = Column(String(40), nullable=True)
    evidence = Column(JSON, nullable=True)

    def __repr__(self):
        return f"<CustomerOrderEvent({self.so_number} {self.stage})>"


class CustomerDelayAlert(Base):
    """Pending customer delay-alert draft for one sales order.

    Created only when an Upwardor purchase order is still unshipped 35 days
    after the acknowledgement or send/order date. Nothing on this row sends
    mail. Approve & Send is an explicit staff click.
    """

    __tablename__ = "customer_delay_alerts"

    id = Column(Integer, primary_key=True, index=True)
    so_number = Column(String(40), nullable=False, unique=True, index=True)
    customer_name = Column(String(255), nullable=True)
    customer_number = Column(String(40), nullable=True, index=True)
    customer_email = Column(String(255), nullable=True)
    po_number = Column(String(40), nullable=True)
    upwardor_ack = Column(String(80), nullable=True)
    clock_start = Column(Date, nullable=True)
    days_waiting = Column(Integer, nullable=False, default=0)
    days_past_threshold = Column(Integer, nullable=False, default=0)
    board_status = Column(String(120), nullable=True)
    stage = Column(String(60), nullable=True)
    subject = Column(String(200), nullable=False)
    body = Column(Text, nullable=False)
    status = Column(String(20), nullable=False, default="pending", index=True)
    snooze_until = Column(Date, nullable=True)
    sent_at = Column(DateTime, nullable=True)
    sent_by_user_id = Column(Integer, nullable=True)
    last_error = Column(String(400), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<CustomerDelayAlert({self.so_number} {self.status})>"


class CustomerQuoteHistory(Base):
    """Six-month mirror of a Business Central sales quote for the portal.

    ``source`` is ``portal`` when the quote was created from a saved
    customer configuration, otherwise ``staff``. ``lines_json`` stores
    customer-safe line snapshots used for reprice diffs. Cost and margin
    never belong in this column.
    """

    __tablename__ = "customer_quote_history"

    bc_quote_id = Column(String(100), primary_key=True)
    number = Column(String(50), nullable=True, index=True)
    bc_customer_id = Column(String(100), nullable=True, index=True)
    customer_number = Column(String(40), nullable=True, index=True)
    document_date = Column(Date, nullable=True)
    due_date = Column(Date, nullable=True)
    status = Column(String(30), nullable=False, default="open")
    total = Column(Numeric(12, 2), nullable=True)
    external_doc_no = Column(String(80), nullable=True)
    converted_so = Column(String(40), nullable=True)
    source = Column(String(20), nullable=False, default="staff")
    lines_json = Column(JSON, nullable=True)
    synced_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<CustomerQuoteHistory({self.number} {self.status})>"


class QuoteRepriceRun(Base):
    """One live reprice. Accepting writes a new BC quote and leaves the original."""

    __tablename__ = "quote_reprice_runs"

    id = Column(Integer, primary_key=True, index=True)
    bc_quote_id = Column(String(100), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    old_total = Column(Numeric(12, 2), nullable=True)
    new_total = Column(Numeric(12, 2), nullable=True)
    diff_json = Column(JSON, nullable=True)
    accepted_quote_id = Column(String(100), nullable=True)
    accepted_quote_number = Column(String(50), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f"<QuoteRepriceRun({self.bc_quote_id} -> {self.accepted_quote_number})>"


class InstallHandoff(Base):
    """Internal request to hand a portal quote or order to Elevated Doors.

    Creating a row never sends email. Staff review the queue and decide
    whether to contact Elevated Doors.
    """

    __tablename__ = "install_handoffs"

    id = Column(String(36), primary_key=True)
    customer_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    bc_customer_id = Column(String(100), nullable=True, index=True)
    source_type = Column(String(20), nullable=False, index=True)  # quote | order
    source_id = Column(String(100), nullable=False, index=True)
    source_number = Column(String(50), nullable=True)
    site_address = Column(Text, nullable=True)
    contact_name = Column(String(255), nullable=True)
    contact_phone = Column(String(50), nullable=True)
    notes = Column(Text, nullable=True)
    status = Column(String(20), nullable=False, default="new", index=True)
    internal_notes = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, onupdate=datetime.utcnow)

    customer = relationship("User", back_populates="install_handoffs")

    def __repr__(self):
        return f"<InstallHandoff(id={self.id}, source={self.source_type}:{self.source_id}, status={self.status})>"

