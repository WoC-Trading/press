# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import MagicMock, Mock, PropertyMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from hcloud import APIException
from hcloud.actions import ActionFailedException
from hcloud.zones import ZoneRecord

from press.press.doctype.proxy_server.test_proxy_server import create_test_proxy_server
from press.press.doctype.root_domain.root_domain import RootDomain
from press.press.doctype.root_domain.test_root_domain import create_test_root_domain


def hetzner_client(zone_names=("hz.dev",), rrsets=()):
	"""A mocked hcloud Client. get_rrset answers "not_found" until a test sets a record."""
	client = MagicMock()
	zones = []
	for zone_name in zone_names:
		zone = Mock()
		zone.name = zone_name  # Mock(name=...) names the mock, it does not set the attribute
		zones.append(zone)
	client.zones.get_all.return_value = zones
	client.zones.get_rrset.side_effect = APIException(code="not_found", message="not found", details={})
	client.zones.get_rrset_all.return_value = list(rrsets)
	return client


def rrset(name, value, ttl=600):
	record_set = Mock(ttl=ttl, records=[ZoneRecord(value=value)])
	record_set.name = name
	return record_set


def use_client(client):
	return patch("press.press.doctype.root_domain.root_domain.HetznerClient", return_value=client)


def create_hetzner_root_domain(name: str):
	return create_test_root_domain(name, dns_provider="Hetzner")


class TestHetznerZoneAndNames(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def zone_for(self, root_domain, zone_names):
		with use_client(hetzner_client(zone_names)):
			return create_hetzner_root_domain(root_domain).hetzner_zone.name

	def test_zone_with_the_longest_matching_name_is_chosen(self):
		zone = self.zone_for("a.cloud.example.com", ["example.com", "cloud.example.com"])
		self.assertEqual(zone, "cloud.example.com")

	def test_root_domain_below_the_zone_apex_uses_the_apex_zone(self):
		self.assertEqual(self.zone_for("cloud.example.com", ["example.com"]), "example.com")

	def test_zone_match_uses_whole_name_parts(self):
		zone = self.zone_for("notexample.com", ["example.com", "notexample.com"])
		self.assertEqual(zone, "notexample.com")

	def test_missing_zone_raises_an_error_that_names_the_root_domain(self):
		with self.assertRaisesRegex(frappe.ValidationError, "No Hetzner DNS zone found for notexample.com"):
			self.zone_for("notexample.com", ["example.com"])

	def test_full_names_become_relative_lower_case_names_without_a_final_dot(self):
		with use_client(hetzner_client(["hz.dev"])):
			domain = create_hetzner_root_domain("hz.dev")
			self.assertEqual(domain._hetzner_relative_name("Site1.HZ.dev."), "site1")
			self.assertEqual(domain._hetzner_relative_name("a.b.hz.dev"), "a.b")
			self.assertEqual(domain._hetzner_relative_name("hz.dev"), "@")

	def test_name_outside_the_zone_raises_an_error(self):
		with use_client(hetzner_client(["hz.dev"])):
			domain = create_hetzner_root_domain("hz.dev")
			with self.assertRaisesRegex(
				frappe.ValidationError, "site1.nothz.dev is not in the Hetzner DNS zone hz.dev"
			):
				domain._hetzner_relative_name("site1.nothz.dev")


class TestHetznerRecords(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.client = hetzner_client()
		patcher = use_client(self.client)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.zone = self.client.zones.get_all.return_value[0]
		self.domain = create_hetzner_root_domain("hz.dev")

	def tearDown(self):
		frappe.db.rollback()

	def existing(self, record_set):
		self.client.zones.get_rrset.side_effect = None
		self.client.zones.get_rrset.return_value = record_set

	def test_upsert_creates_a_missing_record_and_waits_for_the_action(self):
		self.domain.upsert_hetzner_record("Site1.hz.dev", "CNAME", "n1.hz.dev", 600)
		self.client.zones.create_rrset.assert_called_once_with(
			self.zone, name="site1", type="CNAME", ttl=600, records=[ZoneRecord(value="n1.hz.dev.")]
		)
		self.client.zones.create_rrset.return_value.action.wait_until_finished.assert_called_once_with(10)

	def test_cname_value_gets_exactly_one_final_dot(self):
		self.domain.upsert_hetzner_record("site1.hz.dev", "CNAME", "N1.hz.dev.", 600)
		records = self.client.zones.create_rrset.call_args.kwargs["records"]
		self.assertEqual(records, [ZoneRecord(value="n1.hz.dev.")])

	def test_a_record_value_gets_no_final_dot(self):
		self.domain.upsert_hetzner_record("f1.hz.dev", "A", "10.0.0.1", 300)
		records = self.client.zones.create_rrset.call_args.kwargs["records"]
		self.assertEqual(records, [ZoneRecord(value="10.0.0.1")])

	def test_upsert_sets_records_when_the_value_differs_and_keeps_the_ttl(self):
		record_set = rrset("site1", "n2.hz.dev.")
		self.existing(record_set)
		self.domain.upsert_hetzner_record("site1.hz.dev", "CNAME", "n1.hz.dev", 600)
		self.client.zones.set_rrset_records.assert_called_once_with(
			record_set, [ZoneRecord(value="n1.hz.dev.")]
		)
		self.client.zones.set_rrset_records.return_value.wait_until_finished.assert_called_once_with(10)
		self.client.zones.change_rrset_ttl.assert_not_called()

	def test_upsert_changes_only_the_ttl_when_only_the_ttl_differs(self):
		record_set = rrset("site1", "n1.hz.dev.", ttl=300)
		self.existing(record_set)
		self.domain.upsert_hetzner_record("site1.hz.dev", "CNAME", "n1.hz.dev", 600)
		self.client.zones.change_rrset_ttl.assert_called_once_with(record_set, 600)
		self.client.zones.change_rrset_ttl.return_value.wait_until_finished.assert_called_once_with(10)
		self.client.zones.set_rrset_records.assert_not_called()

	def test_upsert_sends_nothing_when_value_and_ttl_are_the_same(self):
		self.existing(rrset("site1", "n1.hz.dev."))
		self.domain.upsert_hetzner_record("site1.hz.dev", "CNAME", "n1.hz.dev", 600)
		self.client.zones.create_rrset.assert_not_called()
		self.client.zones.set_rrset_records.assert_not_called()
		self.client.zones.change_rrset_ttl.assert_not_called()

	def test_a_failed_action_raises(self):
		action = self.client.zones.create_rrset.return_value.action
		action.wait_until_finished.side_effect = ActionFailedException(
			action=Mock(error=None, command="create_rrset", id=1)
		)
		with self.assertRaises(ActionFailedException):
			self.domain.upsert_hetzner_record("site1.hz.dev", "CNAME", "n1.hz.dev", 600)

	def test_delete_removes_a_record_with_the_same_value_and_waits(self):
		record_set = rrset("site1", "n1.hz.dev.")
		self.existing(record_set)
		self.domain.delete_hetzner_record("site1.hz.dev", "CNAME", "n1.hz.dev")
		self.client.zones.delete_rrset.assert_called_once_with(record_set)
		self.client.zones.delete_rrset.return_value.action.wait_until_finished.assert_called_once_with(10)

	def test_delete_leaves_a_record_that_points_elsewhere(self):
		self.existing(rrset("site1", "n2.hz.dev."))
		self.domain.delete_hetzner_record("site1.hz.dev", "CNAME", "n1.hz.dev")
		self.client.zones.delete_rrset.assert_not_called()

	def test_delete_of_a_missing_record_does_nothing(self):
		self.domain.delete_hetzner_record("site1.hz.dev", "CNAME", "n1.hz.dev")
		self.client.zones.delete_rrset.assert_not_called()

	def test_api_errors_other_than_not_found_are_raised(self):
		self.client.zones.get_rrset.side_effect = APIException(
			code="unauthorized", message="unauthorized", details={}
		)
		with self.assertRaises(APIException):
			self.domain.delete_hetzner_record("site1.hz.dev", "CNAME", "n1.hz.dev")


class TestHetznerOwnNames(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_cname_records_leave_out_names_of_a_longer_root_domain_in_the_same_zone(self):
		rrsets = [rrset("s1.cloud", "n1.example.com."), rrset("s2", "N1.example.com.")]
		with use_client(hetzner_client(["example.com"], rrsets)):
			outer = create_hetzner_root_domain("example.com")
			inner = create_hetzner_root_domain("cloud.example.com")
			self.assertEqual(
				outer.get_hetzner_cname_records(), [{"name": "s2.example.com", "value": "n1.example.com"}]
			)
			self.assertEqual(
				inner.get_hetzner_cname_records(),
				[{"name": "s1.cloud.example.com", "value": "n1.example.com"}],
			)


class TestHetznerRootDomain(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_new_hetzner_root_domain_queues_the_wildcard_certificate(self):
		with patch("press.press.doctype.root_domain.root_domain.frappe.enqueue_doc") as enqueue_doc:
			frappe.get_doc(
				{
					"doctype": "Root Domain",
					"name": "new.hz.dev",
					"default_cluster": "Default",
					"dns_provider": "Hetzner",
					"hetzner_api_token": "token",
				}
			).insert()
		enqueue_doc.assert_called_once_with(
			"Root Domain", "new.hz.dev", "obtain_root_domain_tls_certificate", enqueue_after_commit=True
		)

	def test_new_generic_root_domain_queues_no_certificate(self):
		with patch("press.press.doctype.root_domain.root_domain.frappe.enqueue_doc") as enqueue_doc:
			frappe.get_doc(
				{
					"doctype": "Root Domain",
					"name": "gen.dev",
					"default_cluster": "Default",
					"dns_provider": "Generic",
				}
			).insert()
		enqueue_doc.assert_not_called()

	def test_hetzner_client_uses_the_token_of_the_root_domain(self):
		domain = create_hetzner_root_domain("hz.dev")
		with patch("press.press.doctype.root_domain.root_domain.HetznerClient") as client_class:
			self.assertIs(domain.hetzner_client, client_class.return_value)
		client_class.assert_called_once_with(token="token", poll_interval=6)


class TestHetznerCleanup(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.proxy = create_test_proxy_server().name

	def tearDown(self):
		frappe.db.rollback()

	def deleted_names(self, root, rrsets, active=(), default_proxies=()):
		"""Runs the daily cleanup of one Root Domain and returns the relative names it deleted."""
		client = hetzner_client(["example.com"], rrsets)
		by_name = {record_set.name: record_set for record_set in rrsets}
		client.zones.get_rrset.side_effect = lambda zone, name, record_type: by_name[name]
		with (
			use_client(client),
			patch.object(RootDomain, "boto3_client", new_callable=PropertyMock),
			patch.object(RootDomain, "get_active_domains", return_value=set(active)),
			patch.object(RootDomain, "get_default_cluster_proxies", return_value=list(default_proxies)),
		):
			RootDomain("Root Domain", root).remove_unused_cname_records()
		return sorted(c.args[0].name for c in client.zones.delete_rrset.call_args_list)

	def test_cleanup_deletes_only_inactive_names_that_point_to_an_active_proxy(self):
		create_hetzner_root_domain("example.com")
		proxy = self.proxy + "."
		rrsets = [rrset("live", proxy), rrset("old", proxy), rrset("other", "elsewhere.com.")]
		deleted = self.deleted_names("example.com", rrsets, active=["live.example.com"])
		self.assertEqual(deleted, ["old"])

	def test_cleanup_deletes_active_names_on_a_default_cluster_proxy_because_the_wildcard_covers_them(self):
		create_hetzner_root_domain("example.com")
		rrsets = [rrset("live", self.proxy + ".")]
		deleted = self.deleted_names(
			"example.com", rrsets, active=["live.example.com"], default_proxies=[self.proxy]
		)
		self.assertEqual(deleted, ["live"])

	def test_cleanup_ignores_letter_case_in_press_names(self):
		create_hetzner_root_domain("example.com")
		rrsets = [rrset("live", self.proxy + "."), rrset("old", self.proxy + ".")]
		deleted = self.deleted_names("example.com", rrsets, active=["LIVE.example.com"])
		self.assertEqual(deleted, ["old"])
		deleted = self.deleted_names(
			"example.com", rrsets, active=["live.example.com"], default_proxies=[self.proxy.upper()]
		)
		self.assertEqual(deleted, ["live", "old"])

	def test_cleanup_in_a_shared_zone_touches_only_its_own_root_domain(self):
		for root in ("example.com", "cloud.example.com", "a.example.com", "b.example.com"):
			create_hetzner_root_domain(root)
		proxy = self.proxy + "."
		rrsets = [rrset("s1.cloud", proxy), rrset("s2", proxy), rrset("s3.a", proxy), rrset("s4.b", proxy)]
		self.assertEqual(self.deleted_names("example.com", rrsets), ["s2"])
		self.assertEqual(self.deleted_names("cloud.example.com", rrsets), ["s1.cloud"])
		self.assertEqual(self.deleted_names("a.example.com", rrsets), ["s3.a"])
		self.assertEqual(self.deleted_names("b.example.com", rrsets), ["s4.b"])

	def test_route53_cleanup_is_unchanged(self):
		create_test_root_domain("r53.dev")
		record = {"Name": "old.r53.dev.", "Type": "CNAME", "ResourceRecords": [{"Value": self.proxy}]}
		with (
			use_client(hetzner_client()) as client_class,
			patch.object(RootDomain, "get_dns_record_pages", return_value=[{"ResourceRecordSets": [record]}]),
			patch.object(RootDomain, "get_active_domains", return_value=set()),
			patch.object(RootDomain, "get_default_cluster_proxies", return_value=[]),
			patch.object(RootDomain, "delete_dns_records") as delete_dns_records,
			patch("press.press.doctype.root_domain.root_domain.frappe.db.commit"),
		):
			RootDomain("Root Domain", "r53.dev").remove_unused_cname_records()
		client_class.assert_not_called()
		self.assertEqual([r["Name"] for r in delete_dns_records.call_args.args[0]], ["old.r53.dev"])


class TestHetznerSiteRecordUpdates(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_update_dns_records_for_sites_upserts_each_site_in_hetzner(self):
		create_hetzner_root_domain("hz.dev")
		client = hetzner_client(["hz.dev"])
		with use_client(client), patch.object(RootDomain, "boto3_client", new_callable=PropertyMock):
			RootDomain("Root Domain", "hz.dev").update_dns_records_for_sites(
				["a.hz.dev", "b.hz.dev"], "n1.hz.dev", ttl=600
			)
		created = [(c.kwargs["name"], c.kwargs["records"]) for c in client.zones.create_rrset.call_args_list]
		record = [ZoneRecord(value="n1.hz.dev.")]
		self.assertEqual(created, [("a", record), ("b", record)])

	def test_route53_and_generic_site_record_updates_are_unchanged(self):
		create_test_root_domain("r53.dev")
		create_test_root_domain("gen.dev", dns_provider="Generic")
		with (
			use_client(hetzner_client()) as client_class,
			patch.object(RootDomain, "boto3_client", new_callable=PropertyMock) as boto3_client,
			patch.object(RootDomain, "hosted_zone", new_callable=PropertyMock, return_value="ZONE"),
		):
			route53 = boto3_client.return_value
			RootDomain("Root Domain", "gen.dev").update_dns_records_for_sites(["a.gen.dev"], "n1.gen.dev")
			route53.change_resource_record_sets.assert_not_called()
			RootDomain("Root Domain", "r53.dev").update_dns_records_for_sites(
				["a.r53.dev", "b.r53.dev"], "n1.r53.dev"
			)
		client_class.assert_not_called()
		changes = route53.change_resource_record_sets.call_args.kwargs["ChangeBatch"]["Changes"]
		self.assertEqual([c["ResourceRecordSet"]["Name"] for c in changes], ["a.r53.dev", "b.r53.dev"])
