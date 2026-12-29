import unittest
from kuccps_clusters import (CLUSTERS, SUBJECTS, ESTIMATE_ADJUSTMENT,
                             calculate_cluster_points, calculate_all_clusters, match_slots)

class ClusterRulesTests(unittest.TestCase):
    def test_all_clusters_perfect_grades(self):
        grades = dict.fromkeys(SUBJECTS.values(), 'A')
        self.assertEqual(set(CLUSTERS), set(range(1, 19)))
        for cluster_id in CLUSTERS:
            with self.subTest(cluster=cluster_id):
                score, subjects, failures = calculate_cluster_points(grades, cluster_id)
                self.assertEqual(score, 48 - ESTIMATE_ADJUSTMENT)
                self.assertEqual(len({s['subject'] for s in subjects}), 4)
                self.assertFalse(failures)

    def test_provisional_adjustment(self):
        grades = dict.fromkeys(SUBJECTS.values(), 'B')
        score, _, _ = calculate_cluster_points(grades, 5)
        self.assertEqual(score, 36 - ESTIMATE_ADJUSTMENT)

    def test_portal_agp_override(self):
        grades = dict.fromkeys(SUBJECTS.values(), 'B')
        results, details = calculate_all_clusters(grades, aggregate_override=62)
        self.assertEqual(results['Cluster 5'], '32.713')
        self.assertEqual(details['Cluster 5']['estimate_adjustment'], 3)
        self.assertNotEqual(details['Cluster 5']['unadjusted_estimate'], 36)

    def test_user_portal_grade_sample(self):
        grades = {
            'english': 'C+', 'kiswahili': 'B', 'mathematics_a': 'B',
            'physics': 'B+', 'chemistry': 'C+', 'history': 'B-',
            'geography': 'B+', 'business': 'B+',
        }
        results, _ = calculate_all_clusters(grades, aggregate_override=62)
        self.assertEqual(results['Cluster 1'], '34.171')
        self.assertEqual(results['Cluster 5'], '32.713')

    def test_invalid_aggregate(self):
        with self.assertRaises(ValueError):
            calculate_cluster_points(dict.fromkeys(SUBJECTS.values(), 'A'), 1, aggregate_override=85)

    def test_no_reuse_in_overlapping_slots(self):
        grades = {'mathematics_a': 'A', 'biology': 'A', 'english': 'A',
                  'geography': 'A', 'kiswahili': 'A', 'music': 'A', 'business': 'A'}
        score, _, failures = calculate_cluster_points(grades, 9)
        self.assertEqual(score, 0)
        self.assertTrue(failures)

    def test_optimizes_overlapping_slots(self):
        grades = {'biology': 'A', 'physics': 'B', 'chemistry': 'C', 'history': 'B+'}
        chosen = match_slots((('BIO', 'PHY'), ('BIO',), ('CHE',), ('HAG',)), grades)
        self.assertEqual(chosen[0][0], 'physics')
        self.assertEqual(chosen[1][0], 'biology')

    def test_insufficient_aggregate(self):
        score, _, failures = calculate_cluster_points(
            {'mathematics_a': 'A', 'physics': 'A', 'chemistry': 'A', 'biology': 'A'}, 5)
        self.assertEqual(score, 0)
        self.assertTrue(failures)

if __name__ == '__main__':
    unittest.main()
