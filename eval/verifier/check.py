"""Check a plan from first principles.

It reads the same course data and rule files as the app (the roster snapshot, the
reviewed prerequisites, the requirement YAML) but none of the app's checking code.

- Order: each course not yet done has its prerequisites done or in an earlier term
  (a corequisite may be in the same term).
- Credits: no term not yet done goes over its cap.
- Duplicates: no course, or a cross-listing of it, planned twice.
- Requirements: whether each top-level requirement can be met, by an exact assignment
  of courses (and open slots) to rules. Sharing between rules isn't modelled, so each
  rule is bounded from both sides: unmet if it's unmet even with the rules that may
  share courses checked on their own (looser than the rules, so this is certain), met if
  it's met with every course counting only once among the rules this checker models, and
  undecided in between. A rule using a feature it doesn't model (groups, qualifying
  prerequisites, level mixes, cross-listing caps, credit amounts) is undecided, and so is
  a requirement that depends on one, rather than a guess. Such a rule can still compete
  for a course, so "met" means met as far as the modelled rules go.
"""

from dataclasses import dataclass, field

from app.catalog.store import Catalog
from app.schemas.courses import AllOf, AnyOf, Course, CourseReq, PrereqExpr
from app.schemas.plans import Placement
from app.schemas.requirements import Program, Requirement

# filter fields this checker doesn't model; a rule using one is unchecked
UNMODELLED = ("qualifying_prereq",)
UNMODELLED_RULE = (
    "groups",
    "min_groups",
    "same_subject",
    "max_cross_listed",
    "min_at_level",
    "max_below_level",
    "double_count_except",
)


@dataclass
class Report:
    blocking: list[str] = field(default_factory=list)  # broken order, credits, duplicates
    # top-level requirement id -> True (can be met), False (can't), None (unchecked)
    requirements: dict[str, bool | None] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.blocking

    def unmet(self) -> set[str]:
        return {r for r, met in self.requirements.items() if met is False}


def verify(
    placements: list[Placement],
    terms: list[str],
    catalog: Catalog,
    program: Program | None = None,
    max_credits: int = 18,
    term_caps: dict[str, int] | None = None,
) -> Report:
    report = Report()
    report.blocking += _order(placements, terms, catalog)
    report.blocking += _credits(placements, max_credits, term_caps or {})
    report.blocking += _duplicates(placements, catalog)
    if program is not None:
        report.requirements = _requirements(placements, catalog, program)
    return report


# order, credits, duplicates -----------------------------------------------------------


def _order(placements: list[Placement], terms: list[str], catalog: Catalog) -> list[str]:
    position = {t: i for i, t in enumerate(terms)}
    out = []
    for p in placements:
        course = catalog.get(p.course) if p.course else None
        if course is None or p.status == "completed":
            continue
        here = position.get(p.term, -1)
        earlier, same = set(), set()
        for q in placements:
            if q is p or not q.course:
                continue
            covers = catalog.prereq_credit(q.course)
            if q.status == "completed" or position.get(q.term, -1) < here:
                earlier |= covers
            elif q.term == p.term:
                same |= covers
        if not _met(course.prereqs, earlier, same):
            out.append(f"{p.course} in {p.term} is missing a prerequisite")
    return out


def _met(expr: PrereqExpr | None, earlier: set[str], same: set[str]) -> bool:
    if isinstance(expr, CourseReq):
        return expr.code in earlier or (expr.concurrent and expr.code in same)
    if isinstance(expr, AllOf):
        return all(_met(e, earlier, same) for e in expr.items)
    if isinstance(expr, AnyOf):
        return any(_met(e, earlier, same) for e in expr.items)
    return True  # nothing needed, or a note for a person (instructor permission)


def _credits(placements: list[Placement], max_credits: int, caps: dict[str, int]) -> list[str]:
    out = []
    for term in dict.fromkeys(p.term for p in placements):
        here = [p for p in placements if p.term == term]
        if all(p.status == "completed" for p in here):
            continue
        total, cap = sum(p.credits for p in here), caps.get(term, max_credits)
        if total > cap:
            out.append(f"{term} has {total} credits, over {cap}")
    return out


def _duplicates(placements: list[Placement], catalog: Catalog) -> list[str]:
    out, seen = [], {}
    for p in placements:
        if not p.course:
            continue
        key = min(catalog.equivalents(p.course))
        if key in seen and "planned" in (p.status, seen[key].status):
            out.append(f"{p.course} is in the plan twice")
        seen[key] = p
    return out


# requirements ---------------------------------------------------------------------------


def _requirements(
    placements: list[Placement], catalog: Catalog, program: Program
) -> dict[str, bool | None]:
    tops = [r for s in program.sets for r in s.requirements]
    leaves = [r for top in tops for r in top.walk() if r.kind in ("courses", "filter")]
    checked = [r for r in leaves if _modelled(r)]
    sharing = {r.id for r in checked if r.double_count}
    sharing |= {other for r in checked for other in r.double_count}
    items = [p for p in placements if p.course or p.slot]

    def fits(p: Placement, r: Requirement) -> bool:
        if not p.course:
            return p.slot == r.id
        course = catalog.get(p.course)
        return course is not None and _counts(course, p, r, catalog)

    def assigned(rules: list[Requirement]) -> dict[str, bool]:
        edges = {i: [r.id for r in rules if fits(p, r)] for i, p in enumerate(items)}
        filled = _assign(edges, {r.id: _needed(r) for r in rules})
        return {r.id: filled[r.id] >= _needed(r) for r in rules}

    strict = assigned(checked)  # every course counts once
    loose = assigned([r for r in checked if r.id not in sharing])
    for r in checked:
        if r.id in sharing:
            loose[r.id] = sum(fits(p, r) for p in items) >= _needed(r)
    met: dict[str, bool | None] = {r.id: None for r in leaves}
    for r in checked:
        met[r.id] = True if strict[r.id] else False if not loose[r.id] else None

    def status(r: Requirement) -> bool | None:
        if r.kind == "total_credits":
            if not _modelled(r):
                return None
            course_of = {p.course: catalog.get(p.course) for p in placements if p.course}
            total = sum(
                p.credits
                for p in placements
                if not p.course
                or course_of[p.course] is None
                or _counts(course_of[p.course], p, r, catalog)
            )
            return total >= (r.credits or 0)
        if r.kind in ("courses", "filter"):
            return met[r.id]
        if r.kind == "flag_only":
            return True  # shown for a person to confirm, never checked
        children = [status(c) for c in r.children]
        if r.kind == "all_of":
            if False in children:
                return False
            return None if None in children else True
        if True in children:  # any_of
            return True
        return None if None in children else False

    return {top.id: status(top) for top in tops}


def _modelled(r: Requirement) -> bool:
    if any(getattr(r, name) for name in UNMODELLED_RULE):
        return False
    if r.kind == "filter" and r.count is None:
        return False  # a credit amount rather than a number of courses
    return r.filter is None or not any(getattr(r.filter, name) for name in UNMODELLED)


def _needed(r: Requirement) -> int:
    return r.count if r.count is not None else 1 if r.kind == "filter" else len(r.courses)


def _counts(course: Course, p: Placement, r: Requirement, catalog: Catalog) -> bool:
    codes = catalog.equivalents(course.code)
    if r.kind == "courses":
        return bool(codes & set(r.courses))
    f = r.filter
    if codes & set(f.exclude):
        return False
    if codes & set(f.include):
        return True
    subjects = {c.split()[0] for c in codes}
    if f.subjects and not subjects & set(f.subjects):
        return False
    if subjects & set(f.exclude_subjects) and not subjects - set(f.exclude_subjects):
        return False
    if f.min_level is not None and course.level < f.min_level:
        return False
    if f.max_level is not None and course.level > f.max_level:
        return False
    if any(course.level < f.min_level_for.get(s, 0) for s in subjects):
        return False
    if f.min_credits is not None and p.credits < f.min_credits:
        return False
    if f.attributes_any and not set(course.attributes) & set(f.attributes_any):
        return False
    if f.title_prefix and not course.title.startswith(f.title_prefix):
        return False
    title = course.title.lower()
    return not any(word.lower() in title for word in f.exclude_titles)


def _assign(edges: dict[int, list[str]], need: dict[str, int]) -> dict[str, int]:
    """The most items that can count, each toward one rule and no rule taking more than
    it needs: a maximum matching by augmenting paths. Returns how many each rule got."""
    holder: dict[str, list[int]] = {r: [] for r in need}

    def place(i: int, seen: set[str]) -> bool:
        for r in edges[i]:
            if r in seen:
                continue
            seen.add(r)
            if len(holder[r]) < need[r]:
                holder[r].append(i)
                return True
            for j in list(holder[r]):
                if place(j, seen):
                    holder[r].remove(j)
                    holder[r].append(i)
                    return True
        return False

    for i in edges:
        place(i, set())
    return {r: len(items) for r, items in holder.items()}
