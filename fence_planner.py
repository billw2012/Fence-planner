#!/usr/bin/env python3
"""
fence_planner.py — Calculate materials needed to build a fence.

Usage:
    python fence_planner.py config.json
"""

import argparse
import json
import math
import sys
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class SectionConfig:
    name: str
    length: int       # mm
    mounting: str     # "lawn" | "wall"


@dataclass
class LumberOption:
    length: int     # mm
    cost: float     # cost per piece


@dataclass
class FenceConfig:
    fence_height: int               # mm
    num_rails: int
    preferred_post_spacing: int     # mm
    lawn_post_sink_depth: int       # mm
    available_post_lengths: list    # list[LumberOption], sorted by length
    available_rail_lengths: list    # list[LumberOption], sorted by length
    sections: list                  # list[SectionConfig]


@dataclass
class PostInfo:
    mounting: str      # "lawn" | "wall"
    is_shared: bool    # True if this is a junction post owned by the prior section


@dataclass
class SectionResult:
    config: SectionConfig
    num_spans: int
    actual_spacing: float   # mm
    posts: list             # list[PostInfo]  — includes shared start post if any
    owns_start: bool        # False when start post is shared with prior section

    @property
    def owned_posts(self):
        return [p for p in self.posts if not p.is_shared]


@dataclass
class CutGroup:
    """One group of identical required pieces (e.g. all 2125mm rails)."""
    required_mm: float      # required piece length
    total_needed: int       # total pieces needed
    purchased_length: int   # chosen purchased length (mm)
    unit_cost: float        # cost per purchased piece
    cuts_per_piece: int     # floor(purchased / required)
    total_bought: int       # ceil(total_needed / cuts_per_piece)
    offcut_mm: float        # purchased - required * cuts_per_piece

    @property
    def total_cost(self):
        return self.total_bought * self.unit_cost


@dataclass
class MaterialsSummary:
    post_groups: list       # list[CutGroup]
    rail_groups: list       # list[CutGroup]
    post_holder_count: int
    warnings: list          # list[str]


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def load_config(path: str) -> FenceConfig:
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        sys.exit(f"Error: config file not found: {path}")
    except json.JSONDecodeError as e:
        sys.exit(f"Error: invalid JSON in config file: {e}")

    errors = []

    def require_positive_int(key, d=data):
        val = d.get(key)
        if not isinstance(val, int) or val <= 0:
            errors.append(f"'{key}' must be a positive integer, got: {val!r}")
        return val

    fence_height = require_positive_int("fence_height")
    num_rails = require_positive_int("num_rails")
    preferred_post_spacing = require_positive_int("preferred_post_spacing")
    lawn_post_sink_depth = require_positive_int("lawn_post_sink_depth")

    def require_lumber_list(key):
        val = data.get(key)
        if not isinstance(val, list) or len(val) == 0:
            errors.append(f"'{key}' must be a non-empty list")
            return []
        options = []
        for i, v in enumerate(val):
            if not isinstance(v, dict):
                errors.append(f"'{key}[{i}]' must be an object with 'length' and 'cost'")
                continue
            length = v.get("length")
            cost = v.get("cost")
            if not isinstance(length, int) or length <= 0:
                errors.append(f"'{key}[{i}].length' must be a positive integer, got: {length!r}")
            if not isinstance(cost, (int, float)) or cost < 0:
                errors.append(f"'{key}[{i}].cost' must be a non-negative number, got: {cost!r}")
            options.append(LumberOption(length=length, cost=float(cost)))
        return sorted(options, key=lambda o: o.length)

    available_post_lengths = require_lumber_list("available_post_lengths")
    available_rail_lengths = require_lumber_list("available_rail_lengths")

    raw_sections = data.get("sections")
    if not isinstance(raw_sections, list) or len(raw_sections) == 0:
        errors.append("'sections' must be a non-empty list")
        raw_sections = []

    sections = []
    for i, s in enumerate(raw_sections):
        if not isinstance(s, dict):
            errors.append(f"sections[{i}] must be an object")
            continue
        name = s.get("name", f"Section {i+1}")
        length = s.get("length")
        mounting = s.get("mounting")
        if not isinstance(length, int) or length <= 0:
            errors.append(f"sections[{i}] 'length' must be a positive integer, got: {length!r}")
        if mounting not in ("lawn", "wall"):
            errors.append(f"sections[{i}] 'mounting' must be \"lawn\" or \"wall\", got: {mounting!r}")
        sections.append(SectionConfig(name=name, length=length, mounting=mounting))

    if errors:
        sys.exit("Config errors:\n" + "\n".join(f"  - {e}" for e in errors))

    return FenceConfig(
        fence_height=fence_height,
        num_rails=num_rails,
        preferred_post_spacing=preferred_post_spacing,
        lawn_post_sink_depth=lawn_post_sink_depth,
        available_post_lengths=available_post_lengths,
        available_rail_lengths=available_rail_lengths,
        sections=sections,
    )


# ---------------------------------------------------------------------------
# Core calculations
# ---------------------------------------------------------------------------

def select_best_purchased(required_mm: float, total_needed: int, available: list):
    """
    Find the purchased length (LumberOption) that minimises total cost.
    Returns a CutGroup, or None if no available option covers the requirement.
    """
    best = None
    for option in available:
        if option.length < required_mm:
            continue
        cuts = int(option.length / required_mm)   # floor via int() on a float
        if cuts == 0:
            continue
        bought = math.ceil(total_needed / cuts)
        total_cost = bought * option.cost
        offcut = option.length - required_mm * cuts
        if best is None or total_cost < best.total_cost or (
                total_cost == best.total_cost and option.length < best.purchased_length):
            best = CutGroup(
                required_mm=required_mm,
                total_needed=total_needed,
                purchased_length=option.length,
                unit_cost=option.cost,
                cuts_per_piece=cuts,
                total_bought=bought,
                offcut_mm=offcut,
            )
    return best


def compute_sections(config: FenceConfig) -> list:
    """Compute geometry and post ownership for every section."""
    results = []
    for i, sec in enumerate(config.sections):
        num_spans = math.ceil(sec.length / config.preferred_post_spacing)
        actual_spacing = sec.length / num_spans
        num_posts = num_spans + 1
        is_first = (i == 0)

        prior_mounting = results[-1].config.mounting if results else None

        posts = []
        for p in range(num_posts):
            is_shared = (p == 0 and not is_first)
            if is_shared:
                # Shared junction post is wall-mounted if either neighbour is wall-mounted
                mounting = "wall" if (prior_mounting == "wall" or sec.mounting == "wall") else "lawn"
            else:
                mounting = sec.mounting
            posts.append(PostInfo(mounting=mounting, is_shared=is_shared))

        results.append(SectionResult(
            config=sec,
            num_spans=num_spans,
            actual_spacing=actual_spacing,
            posts=posts,
            owns_start=not posts[0].is_shared,
        ))
    return results


def tally_materials(results: list, config: FenceConfig) -> MaterialsSummary:
    warnings = []

    # --- Posts ---
    # Group owned posts by required length
    from collections import defaultdict
    post_needs = defaultdict(int)  # required_mm -> count
    post_holder_count = 0

    for sr in results:
        for post in sr.owned_posts:
            if post.mounting == "lawn":
                req = config.fence_height + config.lawn_post_sink_depth
            else:
                req = config.fence_height
                post_holder_count += 1
            post_needs[req] += 1

    post_groups = []
    for req_mm, count in sorted(post_needs.items()):
        group = select_best_purchased(req_mm, count, config.available_post_lengths)
        if group is None:
            warnings.append(
                f"No available post length covers {req_mm}mm "
                f"(need for {'lawn' if req_mm > config.fence_height else 'wall'} posts). "
                f"Longest available: {config.available_post_lengths[-1].length}mm."
            )
        else:
            post_groups.append(group)

    # --- Rails ---
    # Group by required rail length (actual_spacing, rounded to avoid float noise)
    rail_needs = defaultdict(int)  # required_mm (float) -> count
    # Use a rounded key for grouping; keep the float for display
    span_map = {}  # rounded_key -> actual float

    for sr in results:
        # Round to nearest 0.1mm for grouping
        key = round(sr.actual_spacing, 1)
        rail_needs[key] += sr.num_spans * config.num_rails
        span_map[key] = sr.actual_spacing

    rail_groups = []
    for key in sorted(rail_needs.keys()):
        req_mm = span_map[key]
        count = rail_needs[key]
        group = select_best_purchased(req_mm, count, config.available_rail_lengths)
        if group is None:
            warnings.append(
                f"No available rail length covers {req_mm:.1f}mm span. "
                f"Longest available: {config.available_rail_lengths[-1].length}mm."
            )
        else:
            # Store the true float required_mm
            group.required_mm = req_mm
            rail_groups.append(group)

    return MaterialsSummary(
        post_groups=post_groups,
        rail_groups=rail_groups,
        post_holder_count=post_holder_count,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Output formatting
# ---------------------------------------------------------------------------

def fmt_mm(mm):
    """Format mm value: show as integer if whole, else 1 decimal place."""
    if isinstance(mm, float) and mm == int(mm):
        return f"{int(mm)}mm"
    return f"{mm:.1f}mm" if isinstance(mm, float) else f"{mm}mm"


def format_output(results: list, summary: MaterialsSummary, config: FenceConfig) -> str:
    lines = []
    lines.append("Fence Planner - Material Calculator")
    lines.append("=" * 50)
    lines.append("")

    total_owned_posts = sum(len(sr.owned_posts) for sr in results)
    total_spans = sum(sr.num_spans for sr in results)

    for i, sr in enumerate(results, 1):
        shared_note = "  (start post shared with prior section)" if not sr.owns_start else ""
        lines.append(f"Section {i}: {sr.config.name} ({sr.config.mounting})")
        lines.append(f"  Length:          {fmt_mm(sr.config.length)}")
        lines.append(f"  Spans:           {sr.num_spans}")
        lines.append(f"  Actual spacing:  {fmt_mm(sr.actual_spacing)}")
        lines.append(f"  Posts (owned):   {len(sr.owned_posts)}{shared_note}")
        lines.append("")

    lines.append("=" * 50)
    lines.append("SUMMARY")
    lines.append(f"  Total sections:  {len(results)}")
    lines.append(f"  Total spans:     {total_spans}")
    lines.append(f"  Total posts:     {total_owned_posts}")
    lines.append("")

    lines.append("=" * 50)
    lines.append("MATERIALS TO BUY")
    lines.append("=" * 50)
    lines.append("")

    total_cost = 0.0

    if summary.post_groups:
        lines.append("Posts:")
        for g in summary.post_groups:
            offcut_str = f", {fmt_mm(g.offcut_mm)} offcut" if g.offcut_mm > 0 else ", no offcut"
            lines.append(
                f"  {g.total_bought:>4} x {fmt_mm(g.purchased_length)} @ {g.unit_cost:.2f}"
                f"  = {g.total_cost:>8.2f}"
                f"  ({g.cuts_per_piece} cut/piece{offcut_str})"
                f"  [required: {fmt_mm(g.required_mm)}]"
            )
            total_cost += g.total_cost
        lines.append("")

    if summary.post_holder_count > 0:
        lines.append(f"Post holders:  {summary.post_holder_count}")
        lines.append("")

    if summary.rail_groups:
        lines.append("Rails:")
        for g in summary.rail_groups:
            offcut_str = f", {fmt_mm(g.offcut_mm)} offcut" if g.offcut_mm > 0 else ", no offcut"
            lines.append(
                f"  {g.total_bought:>4} x {fmt_mm(g.purchased_length)} @ {g.unit_cost:.2f}"
                f"  = {g.total_cost:>8.2f}"
                f"  ({g.cuts_per_piece} cut/piece{offcut_str})"
                f"  [required: {fmt_mm(g.required_mm)}]"
            )
            total_cost += g.total_cost
        lines.append("")

    lines.append(f"TOTAL LUMBER COST:  {total_cost:.2f}")
    lines.append("")

    if summary.warnings:
        lines.append("=" * 50)
        lines.append("WARNINGS")
        for w in summary.warnings:
            lines.append(f"  ! {w}")
        lines.append("")
    else:
        lines.append("(no warnings)")
        lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Calculate fence materials from a JSON config file."
    )
    parser.add_argument("config", help="Path to JSON config file")
    args = parser.parse_args()

    config = load_config(args.config)
    results = compute_sections(config)
    summary = tally_materials(results, config)
    print(format_output(results, summary, config))


if __name__ == "__main__":
    main()
