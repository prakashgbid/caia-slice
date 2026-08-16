"""Deterministic structured-artifact generators for the planning factories.

v1 is rule-based (deterministic, reproducible, zero-cost, no-human-in-loop).
Each generator has a single seam (`generate_*`) so SF-32 LLM enrichment can be
swapped in behind the same contract without touching factory wiring.
"""
from __future__ import annotations

import re

DOMAIN_MAP = {
    # keyword -> (bounded context, entities, events)
    "neighborhood": ("Community", ["Neighborhood", "Resident", "Post"],
                     ["ResidentJoined", "PostPublished"]),
    "communit": ("Community", ["Neighborhood", "Resident", "Post"],
                 ["ResidentJoined", "PostPublished"]),
    "econom": ("Commerce", ["Order", "Listing", "Price"],
               ["ListingPublished", "OrderPlaced"]),
    "market": ("Commerce", ["Order", "Listing", "Price"],
               ["ListingPublished", "OrderPlaced"]),
    "shop": ("Merchant", ["Shop", "Product", "Inventory"],
             ["ShopOnboarded", "ProductListed"]),
    "business": ("Merchant", ["Business", "Profile", "Category"],
                 ["BusinessRegistered", "ProfileUpdated"]),
    "service": ("Services", ["ServiceProvider", "Booking", "Skill"],
                ["ProviderOnboarded", "BookingRequested"]),
    "work": ("Work", ["JobPosting", "Application", "Worker"],
             ["JobPosted", "ApplicationSubmitted"]),
    "search": ("Discovery", ["SearchQuery", "SearchResult", "Facet"],
               ["SearchExecuted", "ResultClicked"]),
    "platform": ("Discovery", ["SearchQuery", "SearchResult", "Facet"],
                 ["SearchExecuted", "ResultClicked"]),
    "pay": ("Payments", ["Wallet", "Transaction", "Payout"],
            ["PaymentCaptured", "PayoutScheduled"]),
    "deliver": ("Logistics", ["Delivery", "Route", "Courier"],
                ["DeliveryDispatched", "DeliveryCompleted"]),
    "content": ("Content", ["Article", "MediaAsset", "Page"],
                ["ArticlePublished", "PageViewed"]),
}


def _title(idea: str) -> str:
    words = re.sub(r"\s+", " ", idea.strip()).split(" ")
    return " ".join(words[:10]).title()


def generate_vision(idea: str) -> dict:
    low = idea.lower()
    users = set()
    if any(k in low for k in ("neighborhood", "local", "communit")):
        users.update(["Local residents", "Neighborhood merchants"])
    if any(k in low for k in ("shop", "market", "econom", "business")):
        users.update(["Small business owners", "Local shoppers"])
    if "work" in low or "job" in low:
        users.add("Local workers and job seekers")
    if "service" in low:
        users.add("Independent service providers")
    if not users:
        users.add("End users of the described product")
    return {
        "title": _title(idea),
        "raw_idea": idea,
        "problem_statement": (
            "Local economic activity is fragmented across disconnected tools; "
            "participants lack a single trusted platform to discover, transact "
            "and collaborate within their own neighborhood."
        ),
        "target_users": sorted(users),
        "value_props": [
            "Single discovery surface for everything local (businesses, products, work, services)",
            "Structured public pages that monetize via traffic before transactional features ship",
            "Network effects: each neighborhood onboarded strengthens adjacent ones",
        ],
        "scope_in": [
            "Public discovery pages (homepage, search results, detail pages)",
            "Structured taxonomy-driven catalog surfaces",
            "SEO/ad-revenue-ready page architecture",
        ],
        "scope_out": [
            "Cart, checkout, payments, wallets (deferred per MVP scope)",
            "Order management and PIM",
        ],
        "assumptions": [
            "MVP monetizes via public-page ad revenue",
            "Derived taxonomies (StolBiz/StolShop/StolWork/StolServ) drive structure",
        ],
    }


def generate_feasibility(vision: dict) -> dict:
    low = vision["raw_idea"].lower()
    reuse = 0.9 if any(k in low for k in ("stolution", "neighborhood", "local")) else 0.6
    dims = {
        "technical": 0.85,   # stack + monorepo + factory services already exist
        "reuse": reuse,      # packages-first doctrine, existing taxonomies/pages
        "cost": 0.95,        # $0-recurring mandate holds; self-hosted infra
        "time_to_thin_slice": 0.8,
        "market": 0.7,
    }
    score = round(sum(dims.values()) / len(dims), 3)
    return {
        "score": score,
        "dimensions": dims,
        "rationale": (
            "High reuse against the existing Stolution monorepo (packages-first), "
            "zero-recurring-cost infra is already provisioned, and the MVP scope "
            "(public pages first) matches the platform's ratified revenue path. "
            "Market risk is moderate and dominated by execution speed."
        ),
        "recommendation": "PROCEED" if score >= 0.6 else "REVISE",
        "thin_slice_hint": "Ship one public-page discovery component end-to-end first.",
    }


def generate_bounded_contexts(vision: dict) -> dict:
    low = (vision["raw_idea"] + " " + " ".join(vision["scope_in"])).lower()
    contexts: dict[str, dict] = {}
    for kw, (name, entities, events) in DOMAIN_MAP.items():
        if kw in low and name not in contexts:
            contexts[name] = {
                "name": name,
                "responsibility": f"Owns the {name.lower()} domain within the platform.",
                "entities": entities,
                "domain_events": events,
            }
    contexts.setdefault("Discovery", {
        "name": "Discovery",
        "responsibility": "Owns search, browse and public discovery surfaces.",
        "entities": ["SearchQuery", "SearchResult", "Facet"],
        "domain_events": ["SearchExecuted", "ResultClicked"],
    })
    contexts["IdentityAccess"] = {
        "name": "IdentityAccess",
        "responsibility": "Authentication, authorization, profile identity.",
        "entities": ["User", "Role", "Session"],
        "domain_events": ["UserRegistered", "SessionStarted"],
    }
    names = list(contexts)
    relationships = [
        {"upstream": "IdentityAccess", "downstream": n, "kind": "customer-supplier"}
        for n in names if n != "IdentityAccess"
    ]
    if "Discovery" in contexts:
        relationships += [
            {"upstream": n, "downstream": "Discovery", "kind": "published-language"}
            for n in names if n not in ("Discovery", "IdentityAccess")
        ]
    return {"contexts": list(contexts.values()), "relationships": relationships,
            "modelling_notes": "Derived rule-based from vision scope; LLM enrichment is the SF-65 v2 seam."}


def generate_component_spec(vision: dict, contexts: dict, ihash: str) -> dict:
    """Pick ONE thin vertical UI component in the Discovery context."""
    component = "FeaturedCategoryBadge"
    return {
        "component": component,
        "context": "Discovery",
        "package": "packages/business-components",
        "path": f"packages/business-components/src/caia-generated/{component}/{component}.tsx",
        "purpose": (
            "Small, self-contained public-page component that marks a category as "
            "featured on discovery surfaces (homepage carousel, SRP facets). "
            "Chosen as the thin vertical slice: real, shippable, <30 min factory wall time."
        ),
        "props": [
            {"name": "label", "type": "string", "required": True},
            {"name": "tone", "type": "'default' | 'accent'", "required": False},
            {"name": "ariaLabel", "type": "string", "required": False},
        ],
        "api_contract": {
            "consumes": [{
                "method": "GET",
                "path": "/api/v1/discovery/featured-categories",
                "response": {"categories": [{"id": "string", "label": "string", "featured": "boolean"}]},
            }],
            "emits_events": ["caia.demo.badge_rendered.v1"],
        },
        "acceptance_criteria": [
            "Renders label text with featured styling and accessible role",
            "tone='accent' switches to accent colorway",
            "Unit test covers default render and accent tone",
        ],
        "idempotency_key": ihash,
    }


def generate_component_code(spec: dict) -> dict[str, str]:
    """Returns {repo_path: file_content} for SF-82."""
    c = spec["component"]
    tsx = f"""import React from 'react';

export interface {c}Props {{
  /** Category label shown inside the badge. */
  label: string;
  /** Visual tone; 'accent' highlights operator-curated categories. */
  tone?: 'default' | 'accent';
  /** Accessible label override. */
  ariaLabel?: string;
}}

/**
 * {c} — marks a category as featured on public discovery surfaces.
 *
 * Generated by the CAIA thin vertical slice (STOL-1036): SF-71 spec -> SF-82 code.
 * Provenance: idempotency key {spec['idempotency_key']}.
 */
export const {c}: React.FC<{c}Props> = ({{ label, tone = 'default', ariaLabel }}) => (
  <span
    role="status"
    aria-label={{ariaLabel ?? `Featured category: ${{label}}`}}
    data-tone={{tone}}
    style={{{{
      display: 'inline-flex',
      alignItems: 'center',
      gap: 4,
      padding: '2px 8px',
      borderRadius: 999,
      fontSize: 12,
      fontWeight: 600,
      background: tone === 'accent' ? '#0e7490' : '#f1f5f9',
      color: tone === 'accent' ? '#ffffff' : '#0f172a',
    }}}}
  >
    {{label}}
  </span>
);

export default {c};
"""
    test = f"""import React from 'react';
import {{ render, screen }} from '@testing-library/react';
import {{ {c} }} from './{c}';

describe('{c}', () => {{
  it('renders the label with featured styling', () => {{
    render(<{c} label="Groceries" />);
    const badge = screen.getByRole('status');
    expect(badge).toHaveTextContent('Groceries');
    expect(badge).toHaveAttribute('data-tone', 'default');
  }});

  it('switches to accent tone', () => {{
    render(<{c} label="Local Services" tone="accent" />);
    expect(screen.getByRole('status')).toHaveAttribute('data-tone', 'accent');
  }});
}});
"""
    base = f"packages/business-components/src/caia-generated/{c}"
    return {
        f"{base}/{c}.tsx": tsx,
        f"{base}/{c}.test.tsx": test,
        f"{base}/index.ts": f"export * from './{c}';\nexport {{ default }} from './{c}';\n",
    }
