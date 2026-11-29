# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import call, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from hcloud import APIException
from hcloud.zones import ZoneRecord

from press.press.doctype.root_domain.test_root_domain import create_test_root_domain
from press.press.doctype.root_domain.test_root_domain_hetzner import hetzner_client, use_client


def in_memory_server(doctype, name, domain):
	return frappe.get_doc({"doctype": doctype, "name": name, "domain": domain, "ip": "10.0.0.1"})


class TestServerHetznerDNSRecord(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_proxy_and_app_server_records_are_a_records_with_route53_ttls(self):
		create_test_root_domain("hz.dev", dns_provider="Hetzner")
		client = hetzner_client(["hz.dev"])
		zone = client.zones.get_all.return_value[0]
		with patch("press.press.doctype.server.server.boto3.client") as boto3_client, use_client(client):
			in_memory_server("Proxy Server", "n1.hz.dev", "hz.dev").create_dns_record()
			in_memory_server("Server", "f1.hz.dev", "hz.dev").create_dns_record()
		boto3_client.assert_not_called()
		record = [ZoneRecord(value="10.0.0.1")]
		self.assertEqual(
			client.zones.create_rrset.call_args_list,
			[
				call(zone, name="n1", type="A", ttl=3600, records=record),
				call(zone, name="f1", type="A", ttl=300, records=record),
			],
		)

	def test_server_record_error_is_logged_as_hetzner_dns_record_error(self):
		create_test_root_domain("hz.dev", dns_provider="Hetzner")
		client = hetzner_client(["hz.dev"])
		client.zones.get_rrset.side_effect = APIException(code="unauthorized", message="no", details={})
		with (
			patch("press.press.doctype.server.server.boto3.client"),
			patch("press.press.doctype.server.server.log_error") as log_error,
			use_client(client),
		):
			in_memory_server("Proxy Server", "n1.hz.dev", "hz.dev").create_dns_record()
		self.assertEqual(log_error.call_args.args[0], "Hetzner DNS Record Error")

	def test_route53_server_record_is_unchanged(self):
		create_test_root_domain("r53.dev")
		with (
			patch("press.press.doctype.server.server.boto3.client") as boto3_client,
			use_client(hetzner_client()) as client_class,
		):
			boto3_client.return_value.list_hosted_zones_by_name.return_value = {
				"HostedZones": [{"Name": "r53.dev.", "Id": "/hostedzone/ZONE"}]
			}
			in_memory_server("Proxy Server", "n1.r53.dev", "r53.dev").create_dns_record()
		client_class.assert_not_called()
		change = boto3_client.return_value.change_resource_record_sets.call_args.kwargs
		self.assertEqual(change["HostedZoneId"], "/hostedzone/ZONE")
		self.assertEqual(
			change["ChangeBatch"]["Changes"][0]["ResourceRecordSet"],
			{"Name": "n1.r53.dev", "Type": "A", "TTL": 3600, "ResourceRecords": [{"Value": "10.0.0.1"}]},
		)

	def test_generic_server_record_does_nothing(self):
		create_test_root_domain("gen.dev", dns_provider="Generic")
		with (
			patch("press.press.doctype.server.server.boto3.client") as boto3_client,
			use_client(hetzner_client()) as client_class,
		):
			in_memory_server("Proxy Server", "n1.gen.dev", "gen.dev").create_dns_record()
		boto3_client.assert_not_called()
		client_class.assert_not_called()
