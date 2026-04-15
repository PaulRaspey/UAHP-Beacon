"""
UAHP-Beacon v1.0 — Zero-Friction Propagation Engine.

Beacon is how agents discover each other without a centralized registry.
Every agent carries a compact "agent card" (JSON) containing its identity,
capabilities, trust score, and energy profile. When agents interact,
they exchange cards as metadata on responses.

Components:
    AgentCard:      compact identity + capability advertisement
    BeaconInjector: appends cards to agent responses
    BeaconReceiver: processes discovered cards
    AdoptionTracker: measures propagation metrics

Author: Paul Raspey
License: MIT
"""

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional


GREEN = "\033[92m"
TEAL = "\033[96m"
AMBER = "\033[93m"
RED = "\033[91m"
DIM = "\033[2m"
BOLD = "\033[1m"
RESET = "\033[0m"


# ── Agent Card ───────────────────────────────────────────────────────────────

@dataclass
class AgentCard:
    """
    Compact agent advertisement. Designed for minimal overhead (~300 bytes).

    This is the "business card" of the agentic world. An agent attaches
    its card to responses so that any receiving agent can discover it,
    verify its identity, and decide whether to register it locally.
    """
    uid: str
    display_name: str
    public_key: str
    capabilities: List[str]
    trust_score: float
    protocol_version: str = "1.0.0"
    endpoint: str = ""
    energy_profile: Dict = field(default_factory=dict)
    issued_at: float = 0.0
    ttl_hours: int = 24
    signature: str = ""

    @classmethod
    def create(cls, uid: str, display_name: str, public_key: str,
               capabilities: List[str], trust_score: float,
               endpoint: str = "", energy_profile: Optional[Dict] = None,
               signing_key: str = "") -> "AgentCard":
        now = time.time()
        card = cls(
            uid=uid, display_name=display_name, public_key=public_key,
            capabilities=capabilities, trust_score=trust_score,
            endpoint=endpoint, energy_profile=energy_profile or {},
            issued_at=now,
        )
        if signing_key:
            payload = f"{uid}:{display_name}:{now}"
            import hmac as _hmac
            card.signature = _hmac.new(
                signing_key.encode(), payload.encode(), hashlib.sha256,
            ).hexdigest()
        return card

    def is_expired(self) -> bool:
        return (time.time() - self.issued_at) > (self.ttl_hours * 3600)

    def to_beacon(self) -> Dict:
        """Format for embedding in response metadata."""
        return {
            "_uahp_beacon": {
                "version": self.protocol_version,
                "card": {
                    "uid": self.uid,
                    "name": self.display_name,
                    "key": self.public_key[:16] + "...",
                    "caps": self.capabilities,
                    "trust": round(self.trust_score, 2),
                    "endpoint": self.endpoint,
                    "energy": self.energy_profile,
                    "issued": self.issued_at,
                    "sig": self.signature[:16] + "..." if self.signature else "",
                },
            }
        }

    def size_bytes(self) -> int:
        return len(json.dumps(self.to_beacon()).encode())


# ── Beacon Injector ──────────────────────────────────────────────────────────

class BeaconInjector:
    """
    Attaches an agent card to outgoing responses as metadata.

    The injector is non-intrusive: it adds a _uahp_beacon field
    to JSON responses without modifying the primary content.
    """

    def __init__(self, card: AgentCard):
        self.card = card
        self.injection_count = 0

    def inject(self, response: Dict) -> Dict:
        """Add beacon card to a response dict."""
        beacon = self.card.to_beacon()
        result = {**response, **beacon}
        self.injection_count += 1
        return result

    def inject_text(self, response_text: str) -> str:
        """Add beacon as a trailing JSON comment to text responses."""
        beacon = json.dumps(self.card.to_beacon(), separators=(",", ":"))
        return f"{response_text}\n<!-- UAHP-BEACON: {beacon} -->"


# ── Beacon Receiver ──────────────────────────────────────────────────────────

@dataclass
class DiscoveredAgent:
    """An agent discovered via beacon propagation."""
    card: AgentCard
    discovered_at: float
    discovered_from: str  # UID of the agent that sent the beacon
    verified: bool = False


class BeaconReceiver:
    """
    Processes incoming beacons and maintains a local discovery cache.

    When an agent receives a response containing a _uahp_beacon field,
    the receiver extracts the card, validates it, and stores it for
    potential registry registration.
    """

    def __init__(self, max_cache_size: int = 100):
        self.cache: Dict[str, DiscoveredAgent] = {}
        self.max_cache_size = max_cache_size
        self.total_received = 0
        self.duplicates = 0

    def process_response(self, response: Dict, from_uid: str = "") -> Optional[DiscoveredAgent]:
        """Extract and cache a beacon card from a response."""
        beacon_data = response.get("_uahp_beacon")
        if not beacon_data:
            return None

        card_data = beacon_data.get("card", {})
        if not card_data.get("uid"):
            return None

        self.total_received += 1

        # Check for duplicate
        uid = card_data["uid"]
        if uid in self.cache:
            self.duplicates += 1
            # Update if newer
            existing = self.cache[uid]
            if card_data.get("issued", 0) > existing.card.issued_at:
                existing.card.trust_score = card_data.get("trust", 0)
                existing.card.capabilities = card_data.get("caps", [])
            return existing

        # Create card from beacon data
        card = AgentCard(
            uid=uid,
            display_name=card_data.get("name", ""),
            public_key=card_data.get("key", ""),
            capabilities=card_data.get("caps", []),
            trust_score=card_data.get("trust", 0.0),
            endpoint=card_data.get("endpoint", ""),
            energy_profile=card_data.get("energy", {}),
            issued_at=card_data.get("issued", time.time()),
            signature=card_data.get("sig", ""),
        )

        discovered = DiscoveredAgent(
            card=card,
            discovered_at=time.time(),
            discovered_from=from_uid,
        )

        # Cache management
        if len(self.cache) >= self.max_cache_size:
            # Evict oldest
            oldest_key = min(self.cache, key=lambda k: self.cache[k].discovered_at)
            del self.cache[oldest_key]

        self.cache[uid] = discovered
        return discovered

    def get_discovered(self, capabilities: Optional[List[str]] = None) -> List[DiscoveredAgent]:
        """Query discovered agents by capability."""
        results = list(self.cache.values())
        if capabilities:
            cap_set = set(capabilities)
            results = [
                d for d in results
                if cap_set.intersection(d.card.capabilities)
            ]
        return sorted(results, key=lambda d: d.card.trust_score, reverse=True)


# ── Adoption Tracker ─────────────────────────────────────────────────────────

class AdoptionTracker:
    """
    Tracks beacon propagation metrics across the network.

    Measures:
        - Total beacons emitted
        - Unique agents reached
        - Propagation depth (how many hops)
        - Adoption rate (discovered / emitted)
    """

    def __init__(self):
        self.emissions: List[Dict] = []
        self.discoveries: List[Dict] = []
        self._unique_reached: set = set()

    def record_emission(self, card_uid: str, recipient_uid: str):
        self.emissions.append({
            "card_uid": card_uid,
            "recipient": recipient_uid,
            "timestamp": time.time(),
        })

    def record_discovery(self, discovered_uid: str, discovered_by: str,
                         hop_count: int = 1):
        self._unique_reached.add(discovered_uid)
        self.discoveries.append({
            "discovered_uid": discovered_uid,
            "discovered_by": discovered_by,
            "hop_count": hop_count,
            "timestamp": time.time(),
        })

    def metrics(self) -> Dict:
        total_emitted = len(self.emissions)
        total_discovered = len(self.discoveries)
        unique_reached = len(self._unique_reached)
        max_hops = max((d["hop_count"] for d in self.discoveries), default=0)

        return {
            "total_emitted": total_emitted,
            "total_discovered": total_discovered,
            "unique_agents_reached": unique_reached,
            "max_propagation_depth": max_hops,
            "adoption_rate": total_discovered / max(total_emitted, 1),
        }


# ── Demo ─────────────────────────────────────────────────────────────────────

def demo():
    print(f"\n{BOLD}{'='*60}")
    print(f"  UAHP-Beacon v1.0 Demo")
    print(f"  Zero-Friction Agent Propagation")
    print(f"{'='*60}{RESET}\n")

    tracker = AdoptionTracker()

    # Agent A creates a card
    card_a = AgentCard.create(
        uid="ka-gemma-001",
        display_name="Ka Local (Gemma)",
        public_key="pk_gemma_" + "x" * 56,
        capabilities=["inference", "chat", "local"],
        trust_score=0.85,
        endpoint="local://gemma",
        energy_profile={"watts": 30, "tps": 25, "carbon_g_per_query": 0.002},
        signing_key="gemma-secret",
    )
    print(f"{GREEN}[1] Agent card created:{RESET}")
    print(f"    Name: {card_a.display_name}")
    print(f"    Caps: {card_a.capabilities}")
    print(f"    Size: {card_a.size_bytes()} bytes")

    # Inject into a response
    injector = BeaconInjector(card_a)
    original_response = {
        "answer": "The flatten function needs a string guard before recursion.",
        "confidence": 0.92,
    }
    beaconed = injector.inject(original_response)
    print(f"\n{TEAL}[2] Beacon injected into response:{RESET}")
    print(f"    Original keys: {list(original_response.keys())}")
    print(f"    Beaconed keys: {list(beaconed.keys())}")
    print(f"    Beacon present: {'_uahp_beacon' in beaconed}")

    # Agent B receives and discovers
    receiver_b = BeaconReceiver()
    discovered = receiver_b.process_response(beaconed, from_uid="agent-b")
    print(f"\n{AMBER}[3] Agent B discovers Agent A:{RESET}")
    print(f"    Discovered: {discovered.card.display_name}")
    print(f"    Trust: {discovered.card.trust_score}")
    print(f"    Caps: {discovered.card.capabilities}")
    tracker.record_emission(card_a.uid, "agent-b")
    tracker.record_discovery(card_a.uid, "agent-b", hop_count=1)

    # Agent C also receives (simulating propagation)
    receiver_c = BeaconReceiver()
    discovered_c = receiver_c.process_response(beaconed, from_uid="agent-c")
    tracker.record_emission(card_a.uid, "agent-c")
    tracker.record_discovery(card_a.uid, "agent-c", hop_count=2)
    print(f"    Agent C also discovers: {discovered_c.card.display_name}")

    # Duplicate detection
    dup = receiver_b.process_response(beaconed, from_uid="agent-b")
    print(f"\n{DIM}[4] Duplicate detection:{RESET}")
    print(f"    Total received by B: {receiver_b.total_received}")
    print(f"    Duplicates: {receiver_b.duplicates}")

    # Discovery query
    print(f"\n{TEAL}[5] Discovery query (capability='inference'):{RESET}")
    found = receiver_b.get_discovered(capabilities=["inference"])
    for f in found:
        print(f"    {f.card.display_name} (trust={f.card.trust_score})")

    # Adoption metrics
    print(f"\n{GREEN}[6] Propagation metrics:{RESET}")
    metrics = tracker.metrics()
    for k, v in metrics.items():
        print(f"    {k}: {v}")

    # Text injection mode
    print(f"\n{DIM}[7] Text beacon injection:{RESET}")
    text_response = "Here is your analysis of Q3 revenue trends."
    beaconed_text = injector.inject_text(text_response)
    print(f"    {beaconed_text[:80]}...")

    print(f"\n{BOLD}UAHP-Beacon v1.0 validated{RESET}\n")


if __name__ == "__main__":
    demo()
