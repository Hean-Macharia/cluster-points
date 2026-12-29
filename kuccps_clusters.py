"""Grade-based estimates using the 18 KUCCPS portal examples supplied by the user."""
from math import sqrt

# A provisional grade-based correction. KUCCPS has not published this as
# a universal rule. Keep it separate from the unadjusted estimate.
ESTIMATE_ADJUSTMENT = 3.0
CALCULATION_VERSION = 'portal-18-agp-adjusted-v1'

GRADE_POINTS = dict(zip(
    ('A', 'A-', 'B+', 'B', 'B-', 'C+', 'C', 'C-', 'D+', 'D', 'D-', 'E'),
    range(12, 0, -1)
))

SUBJECTS = {
    'ENG': 'english', 'KIS': 'kiswahili', 'KSL': 'kenya_sign_language',
    'MATA': 'mathematics_a', 'MATB': 'mathematics_b', 'BIO': 'biology',
    'PHY': 'physics', 'CHE': 'chemistry', 'GSC': 'general_science',
    'HAG': 'history', 'GEO': 'geography', 'CRE': 'cre', 'IRE': 'ire',
    'HRE': 'hre', 'HSC': 'homescience', 'ARD': 'arts', 'AGR': 'agriculture',
    'WW': 'woodwork', 'MW': 'metalwork', 'BC': 'building',
    'PM': 'power_mechanics', 'ECT': 'electronics', 'DRD': 'drawing_design',
    'AVT': 'aviation', 'CMP': 'computer', 'FRE': 'french', 'GER': 'german',
    'ARB': 'arabic', 'MUC': 'music', 'BST': 'business',
}

def codes(value):
    return tuple(dict.fromkeys(value.split()))

SCI = 'BIO PHY CHE GSC'
HUM = 'HAG GEO CRE IRE HRE'
TECH = 'HSC ARD AGR WW MW BC PM ECT DRD AVT CMP FRE GER ARB KSL MUC BST'
LANG = 'ENG KIS KSL'
ALL = f'{SCI} {HUM} {TECH}'

def rule(name, *slots):
    return {'name': name, 'description': name, 'slots': tuple(codes(s) for s in slots)}

# Minimum grades below belong to the example programme shown in the portal,
# and can differ between programmes in the same cluster.
CLUSTERS = {
    1: rule('Law', 'ENG KIS', f'MATA MATB {SCI}', HUM, ALL),
    2: rule('Business, Hospitality and Tourism', 'MATA MATB BST', LANG,
            f'{SCI} {HUM}', 'BIO CHE GSC ' + HUM + ' ' + TECH),
    3: rule('Communication, Media and Languages', LANG, f'MATA MATB {SCI}', HUM,
            f'{ALL} PHY'),
    4: rule('Geosciences', 'MATA', 'PHY', 'BIO CHE GEO', 'BIO CHE GSC ' + HUM + ' ' + TECH),
    5: rule('Engineering and Energy', 'MATA', 'PHY', 'CHE', f'BIO {HUM} {TECH}'),
    6: rule('Architecture and Construction', 'MATA', 'PHY', HUM, ALL),
    7: rule('Computing and Information Technology', 'MATA', 'PHY', f'{SCI} {HUM}', ALL),
    8: rule('Agricultural Economics and Agribusiness', 'MATA', 'BIO', 'PHY CHE', ALL),
    9: rule('General and Biological Sciences', 'MATA', SCI, SCI, ALL),
    10: rule('Mathematics, Statistics and Actuarial Science', 'MATA', SCI, HUM, ALL),
    11: rule('Fashion, Textile and Interior Design', 'CHE', 'MATA MATB PHY',
             'HSC ARD DRD BIO', f'ENG KIS {HUM} {TECH}'),
    12: rule('Sports Science', 'BIO GSC', 'MATA MATB', f'{SCI} {HUM}',
             f'ENG KIS {ALL}'),
    13: rule('Medicine and Health Sciences', 'BIO', 'CHE', 'MATA PHY', f'ENG KIS {ALL}'),
    14: rule('History, Archaeology and Geography', 'HAG GEO', LANG,
             f'MATA MATB {SCI}', ALL),
    15: rule('Agriculture, Food and Environment', 'BIO', 'CHE', 'MATA PHY GEO',
             f'ENG KIS {ALL}'),
    16: rule('Music', 'MUC', LANG, f'MATA MATB {SCI} {HUM}', ALL),
    17: rule('Education', 'ENG', f'MATA MATB {SCI}', SCI, f'KIS {ALL}'),
    18: rule('Religious Studies and Theology', 'CRE IRE HRE', LANG,
             f'{SCI} {TECH}', f'{SCI} {TECH}'),
}

# Transcribed examples only. A different programme in the same cluster may
# impose different minimum grades. These are not universal scoring thresholds.
EXAMPLE_ENTRY_GRADES = {
    1: 'Law: ENG / KIS — B',
    2: 'Accountancy example: MAT A / MAT B — C+ or C respectively; BST — C+',
    3: 'Inter-Cultural Studies: no additional subject minimums shown',
    4: 'Geo-Informatics: MAT A / PHY — C or C+ respectively; GEO — C',
    5: 'Aeronautical Engineering: MAT A, PHY, CHE, ENG / KIS — C+',
    6: 'Architecture: MAT A, PHY, ENG / KIS — C+',
    7: 'Applied Statistics with Computing: MAT A — C+ or C; CMP — C+ (as displayed)',
    8: 'Agricultural Resource Management: MAT A — C; BIO / AGR / BST — C / C / C+ respectively',
    9: 'Bachelor of Science: MAT A — C; two of BIO / PHY / CHE — C',
    10: 'Data Science and Analytics: MAT A — C+',
    11: 'Textile and Fashion Design: mean grade C+; no additional subject minimums shown',
    12: 'Exercise and Sport Science: BIO / GSC — C',
    13: 'Dental Surgery: BIO, CHE, MAT A / PHY, ENG / KIS — B',
    14: 'Geography: GEO — C+',
    15: 'Agri Technology and Food Systems: mean C+; BIO / AGR — C / C+ respectively; CHE — C; MAT A / PHY / GEO — C',
    16: 'Music: MUC — C+',
    17: 'Agricultural Education and Extension: BIO and AGR — C+',
    18: 'Biblical Studies: ENG / KIS / KSL — C+',
}

def get_aggregate_points(grades):
    ranked = sorted(((s, GRADE_POINTS[g]) for s, g in grades.items()
                     if g in GRADE_POINTS), key=lambda item: (-item[1], item[0]))[:7]
    return sum(p for _, p in ranked), ranked

def match_slots(slots, grades, minimums=None):
    """Find the highest-scoring assignment with no repeated subject."""
    candidates = []
    for index, slot in enumerate(slots):
        threshold = GRADE_POINTS.get(minimums[index], 0) if minimums else 0
        options = [(SUBJECTS[c], grades[SUBJECTS[c]], GRADE_POINTS[grades[SUBJECTS[c]]])
                   for c in slot if SUBJECTS[c] in grades
                   and grades[SUBJECTS[c]] in GRADE_POINTS
                   and GRADE_POINTS[grades[SUBJECTS[c]]] >= threshold]
        candidates.append(sorted(options, key=lambda x: (-x[2], x[0])))
    best, best_score = None, -1
    def visit(index, used, chosen, score):
        nonlocal best, best_score
        if index == len(candidates):
            if score > best_score:
                best, best_score = list(chosen), score
            return
        for option in candidates[index]:
            subject, grade, points = option
            if subject not in used:
                visit(index + 1, used | {subject}, chosen + [option], score + points)
    visit(0, set(), [], 0)
    return best

def calculate_cluster_points(grades, cluster_id, debug=False, aggregate_override=None):
    if aggregate_override is not None and (type(aggregate_override) is not int or not 0 <= aggregate_override <= 84):
        raise ValueError('Aggregate override must be a whole number from 0 to 84.')
    cluster = CLUSTERS.get(cluster_id)
    if not cluster:
        return 0.0, [], ['Cluster not found']
    chosen = match_slots(cluster['slots'], grades)
    if chosen is None:
        return 0.0, [], ['Four distinct subjects matching the cluster slots are required.']
    aggregate, _ = get_aggregate_points(grades)
    if len([g for g in grades.values() if g in GRADE_POINTS]) < 7:
        return 0.0, [], ['At least seven valid subject grades are required.']
    raw = sum(p for _, _, p in chosen)
    details = [{'subject': s, 'grade': g, 'points': p, 'requirement_index': i + 1,
                'requirement': ' / '.join(cluster['slots'][i])}
               for i, (s, g, p) in enumerate(chosen)]
    if aggregate_override is not None:
        aggregate = aggregate_override
    unadjusted = 48 * sqrt((raw / 48) * (aggregate / 84))
    return round(max(0, unadjusted - ESTIMATE_ADJUSTMENT), 3), details, []

def calculate_all_clusters(grades, aggregate_override=None):
    results, details = {}, {}
    aggregate, _ = get_aggregate_points(grades)
    if aggregate_override is not None:
        aggregate = aggregate_override
    for cluster_id, cluster in CLUSTERS.items():
        points, subjects, failures = calculate_cluster_points(
            grades, cluster_id, aggregate_override=aggregate_override)
        raw_estimate = (48 * sqrt((sum(s['points'] for s in subjects) / 48)
                                  * (aggregate / 84))) if subjects else None
        key = f'Cluster {cluster_id}'
        results[key] = f'{points:.3f}'
        details[key] = {
            'points': points, 'subjects_used': subjects, 'failures': failures,
            'unadjusted_estimate': round(raw_estimate, 3) if raw_estimate is not None else None,
            'estimate_adjustment': ESTIMATE_ADJUSTMENT,
            'description': cluster['description'],
            'slots': [list(slot) for slot in cluster['slots']],
            'example_entry_grades': EXAMPLE_ENTRY_GRADES[cluster_id],
        }
    return results, details
