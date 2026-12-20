import unittest
from collections.abc import Mapping
from typing import Any

import b2_lifecycle as lifecycle

KEEP_PRIOR_VERSIONS = {
    "fileNamePrefix": "",
    "daysFromUploadingToHiding": None,
    "daysFromHidingToDeleting": 30,
}
EXPIRE_COPIES = {
    "fileNamePrefix": "",
    "daysFromUploadingToHiding": 30,
    "daysFromHidingToDeleting": 1,
}


class AssessTest(unittest.TestCase):
    def test_keep_prior_versions_never_expires_unique_names(self) -> None:
        verdict = lifecycle.assess([KEEP_PRIOR_VERSIONS], "ethos")
        self.assertFalse(verdict.ok)
        self.assertIn("never hidden", verdict.message)

    def test_hide_then_delete_expires_copies(self) -> None:
        self.assertTrue(lifecycle.assess([EXPIRE_COPIES], "ethos").ok)

    def test_no_rules_keeps_everything(self) -> None:
        self.assertFalse(lifecycle.assess([], "ethos").ok)

    def test_rule_for_another_folder_does_not_count(self) -> None:
        other = {**EXPIRE_COPIES, "fileNamePrefix": "other/"}
        self.assertFalse(lifecycle.assess([other], "ethos").ok)

    def test_rule_matching_the_folder_prefix_counts(self) -> None:
        scoped = {**EXPIRE_COPIES, "fileNamePrefix": "ethos/"}
        self.assertTrue(lifecycle.assess([scoped], "ethos").ok)

    def test_most_specific_rule_wins(self) -> None:
        scoped = {**EXPIRE_COPIES, "fileNamePrefix": "ethos/"}
        self.assertTrue(lifecycle.assess([KEEP_PRIOR_VERSIONS, scoped], "ethos").ok)

    def test_expiry_shorter_than_the_minimum_is_rejected(self) -> None:
        short = {**EXPIRE_COPIES, "daysFromUploadingToHiding": 3}
        self.assertFalse(lifecycle.assess([short], "ethos").ok)

    def test_hidden_files_must_eventually_be_deleted(self) -> None:
        forever = {**EXPIRE_COPIES, "daysFromHidingToDeleting": None}
        self.assertFalse(lifecycle.assess([forever], "ethos").ok)


class FetchTest(unittest.TestCase):
    def fake_b2(self, rules: list[dict[str, Any]]) -> lifecycle.HttpCall:
        def call(
            url: str, headers: Mapping[str, str], body: Mapping[str, Any] | None
        ) -> Mapping[str, Any]:
            if url == lifecycle.AUTHORIZE_URL:
                self.assertTrue(headers["Authorization"].startswith("Basic "))
                return {
                    "accountId": "acct",
                    "authorizationToken": "token",
                    "apiInfo": {"storageApi": {"apiUrl": "https://api001.example"}},
                }
            self.assertEqual(url, "https://api001.example/b2api/v3/b2_list_buckets")
            self.assertEqual(headers["Authorization"], "token")
            self.assertEqual((body or {}).get("accountId"), "acct")
            return {"buckets": [{"bucketName": "ethos-files", "lifecycleRules": rules}]}

        return call

    def test_reads_the_rules_of_the_named_bucket(self) -> None:
        rules = lifecycle.fetch_rules(
            "id", "secret", "ethos-files", self.fake_b2([EXPIRE_COPIES])
        )
        self.assertEqual(rules, [EXPIRE_COPIES])

    def test_missing_bucket_is_reported(self) -> None:
        with self.assertRaises(LookupError):
            lifecycle.fetch_rules("id", "secret", "other-bucket", self.fake_b2([]))

    def test_remote_is_split_into_bucket_and_folder(self) -> None:
        self.assertEqual(
            lifecycle.split_remote("offsite:ethos-files/ethos"),
            ("ethos-files", "ethos"),
        )
        self.assertEqual(
            lifecycle.split_remote("offsite:ethos-files"), ("ethos-files", "")
        )

    def test_other_providers_are_skipped(self) -> None:
        self.assertEqual(
            lifecycle.main(
                {
                    "RCLONE_CONFIG_OFFSITE_TYPE": "s3",
                    "BACKUP_RCLONE_REMOTE": "offsite:x",
                }
            ),
            3,
        )


if __name__ == "__main__":
    unittest.main()
