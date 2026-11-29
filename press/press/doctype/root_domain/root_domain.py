# Copyright (c) 2021, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import boto3
import frappe
from frappe.core.utils import find
from frappe.model.document import Document
from frappe.utils.caching import redis_cache
from hcloud import APIException
from hcloud import Client as HetznerClient
from hcloud.zones import ZoneRecord

from press.utils import log_error

if TYPE_CHECKING:
	from collections.abc import Iterable

	from press.press.doctype.proxy_server.proxy_server import ProxyServer
	from press.press.doctype.tls_certificate.tls_certificate import TLSCertificate


class RootDomain(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		aws_access_key_id: DF.Data | None
		aws_region: DF.Data | None
		aws_secret_access_key: DF.Password | None
		default_cluster: DF.Link
		default_proxy_server: DF.Link | None
		dns_provider: DF.Literal["AWS Route 53", "Hetzner", "Generic"]
		enabled: DF.Check
		hetzner_api_token: DF.Password | None
		team: DF.Link | None
	# end: auto-generated types

	def after_insert(self):
		if self.dns_provider != "Generic" and not frappe.db.exists(
			"TLS Certificate", {"wildcard": True, "domain": self.name}
		):
			frappe.enqueue_doc(
				self.doctype,
				self.name,
				"obtain_root_domain_tls_certificate",
				enqueue_after_commit=True,
			)

	def obtain_root_domain_tls_certificate(self):
		try:
			rsa_key_size = frappe.db.get_value("Press Settings", "Press Settings", "rsa_key_size")
			frappe.get_doc(
				{
					"doctype": "TLS Certificate",
					"wildcard": True,
					"domain": self.name,
					"rsa_key_size": rsa_key_size,
					"provider": "Let's Encrypt",
				}
			).insert()
		except Exception:
			log_error("Root Domain TLS Certificate Exception")

	@property
	def generic_dns_provider(self):
		if not hasattr(self, "_generic_dns_provider"):
			self._generic_dns_provider = self.dns_provider == "Generic"

		return self._generic_dns_provider

	@property
	def boto3_client(self):
		if not hasattr(self, "_boto3_client"):
			self._boto3_client = boto3.client(
				"route53",
				aws_access_key_id=self.aws_access_key_id,
				aws_secret_access_key=self.get_password("aws_secret_access_key"),
				region_name=self.aws_region,
			)
		return self._boto3_client

	@property
	def hosted_zone(self):
		zones = self.boto3_client.list_hosted_zones_by_name()["HostedZones"]
		return find(reversed(zones), lambda x: self.name.endswith(x["Name"][:-1]))["Id"]

	@property
	def hetzner_client(self):
		if not hasattr(self, "_hetzner_client"):
			self._hetzner_client = HetznerClient(
				token=self.get_password("hetzner_api_token"), poll_interval=6
			)
		return self._hetzner_client

	@property
	def hetzner_zone(self):
		if not hasattr(self, "_hetzner_zone"):
			root = normalize_dns_name(self.name)
			zones = self.hetzner_client.zones.get_all()
			zones = [zone for zone in zones if is_inside_dns_name(root, zone.name)]
			if not zones:
				frappe.throw(f"No Hetzner DNS zone found for {self.name}")
			self._hetzner_zone = max(zones, key=lambda zone: len(zone.name))
		return self._hetzner_zone

	def _hetzner_relative_name(self, name: str) -> str:
		name = normalize_dns_name(name)
		zone_name = self.hetzner_zone.name
		if not is_inside_dns_name(name, zone_name):
			frappe.throw(f"{name} is not in the Hetzner DNS zone {zone_name}")
		if name == zone_name:
			return "@"
		return name[: -len(zone_name) - 1]

	def _get_hetzner_rrset(self, name: str, record_type: str):
		relative_name = self._hetzner_relative_name(name)
		try:
			return self.hetzner_client.zones.get_rrset(self.hetzner_zone, relative_name, record_type)
		except APIException as e:
			if e.code == "not_found":
				return None
			raise

	def upsert_hetzner_record(self, name: str, record_type: str, value: str, ttl: int):
		value = normalize_dns_name(value)
		if record_type == "CNAME":
			# Without a final dot, Hetzner adds the zone name to the value
			value = value + "."
		rrset = self._get_hetzner_rrset(name, record_type)
		if not rrset:
			self._create_hetzner_record(name, record_type, value, ttl)
			return
		zones = self.hetzner_client.zones
		if [record.value for record in rrset.records] != [value]:
			zones.set_rrset_records(rrset, [ZoneRecord(value=value)]).wait_until_finished(10)
		if rrset.ttl != ttl:
			zones.change_rrset_ttl(rrset, ttl).wait_until_finished(10)

	def _create_hetzner_record(self, name: str, record_type: str, value: str, ttl: int):
		response = self.hetzner_client.zones.create_rrset(
			self.hetzner_zone,
			name=self._hetzner_relative_name(name),
			type=record_type,
			ttl=ttl,
			records=[ZoneRecord(value=value)],
		)
		response.action.wait_until_finished(10)

	def delete_hetzner_record(self, name: str, record_type: str, value: str):
		rrset = self._get_hetzner_rrset(name, record_type)
		if not rrset:
			return
		if [normalize_dns_name(record.value) for record in rrset.records] != [normalize_dns_name(value)]:
			return
		self.hetzner_client.zones.delete_rrset(rrset).action.wait_until_finished(10)

	def get_hetzner_cname_records(self) -> list[dict]:
		"""CNAMEs below this Root Domain, without those of a longer Root Domain in the same zone."""
		root = normalize_dns_name(self.name)
		longer_roots = []
		for other in frappe.get_all("Root Domain", pluck="name"):
			other = normalize_dns_name(other)
			if other.endswith("." + root):
				longer_roots.append(other)
		zone_name = self.hetzner_zone.name
		records = []
		for rrset in self.hetzner_client.zones.get_rrset_all(self.hetzner_zone, type=["CNAME"]):
			name = f"{rrset.name}.{zone_name}"
			if not name.endswith("." + root):
				continue
			if any(is_inside_dns_name(name, other) for other in longer_roots):
				continue
			records.append({"name": name, "value": normalize_dns_name(rrset.records[0].value)})
		return records

	def get_dns_record_pages(self) -> Iterable:
		try:
			paginator = self.boto3_client.get_paginator("list_resource_record_sets")
			return paginator.paginate(
				PaginationConfig={"MaxItems": 10000, "PageSize": 300, "StartingToken": "0"},
				HostedZoneId=self.hosted_zone.split("/")[-1],
			)
		except Exception:
			log_error("Route 53 Pagination Error", domain=self.name)
		return []

	def delete_dns_records(self, records: list[str]):
		try:
			changes = []
			for record in records:
				changes.append({"Action": "DELETE", "ResourceRecordSet": record})

			self.boto3_client.change_resource_record_sets(
				ChangeBatch={"Changes": changes}, HostedZoneId=self.hosted_zone
			)

		except Exception:
			log_error("Route 53 Record Deletion Error", domain=self.name)

	def get_sites_being_renamed(self):
		# get sites renamed in Server but doc not renamed in press
		last_hour = datetime.now() - timedelta(hours=1)  # very large bound just to be safe
		renaming_sites = frappe.get_all(
			"Agent Job",
			{"job_type": "Rename Site", "creation": (">=", last_hour)},
			pluck="request_data",
		)
		return [json.loads(d_str)["new_name"] for d_str in renaming_sites]

	def get_active_site_domains(self):
		return frappe.get_all(
			"Site Domain", {"domain": ("like", f"%{self.name}"), "status": "Active"}, pluck="name"
		)

	def get_active_sites(self):
		return frappe.get_all("Site", {"status": ("!=", "Archived"), "domain": self.name}, pluck="name")

	def get_active_domains(self):
		active_domains = self.get_active_sites()
		active_domains.extend(self.get_sites_being_renamed())
		active_domains.extend(self.get_active_site_domains())
		return set(active_domains)

	def get_default_cluster_proxies(self):
		return frappe.get_all(
			"Proxy Server", {"status": "Active", "cluster": self.default_cluster}, pluck="name"
		)

	def remove_unused_cname_records(self):
		if self.dns_provider == "Hetzner":
			self.remove_unused_hetzner_cname_records()
			return

		proxies = frappe.get_all("Proxy Server", {"status": "Active"}, pluck="name")

		default_proxies = self.get_default_cluster_proxies()

		for page in self.get_dns_record_pages():
			to_delete = []

			frappe.db.commit()
			active_domains = self.get_active_domains()

			for record in page["ResourceRecordSets"]:
				# Only look at CNAME records that point to a proxy server
				value = record["ResourceRecords"][0]["Value"]
				if record["Type"] == "CNAME" and value in proxies:
					domain = record["Name"].strip(".")
					# Delete inactive records
					if domain not in active_domains:  # noqa: SIM114
						record["Name"] = domain
						to_delete.append(record)
					# Delete records that point to a proxy in the default_cluster
					# These are covered by * records
					elif value in default_proxies:
						record["Name"] = domain
						to_delete.append(record)
			if to_delete:
				self.delete_dns_records(to_delete)

	def remove_unused_hetzner_cname_records(self):
		proxies = frappe.get_all("Proxy Server", {"status": "Active"}, pluck="name")
		proxies = {normalize_dns_name(proxy) for proxy in proxies}
		default_proxies = {normalize_dns_name(proxy) for proxy in self.get_default_cluster_proxies()}
		try:
			active_domains = {normalize_dns_name(domain) for domain in self.get_active_domains()}
			for record in self.get_hetzner_cname_records():
				# Same rule as Route 53: inactive names, and names covered by the * record
				if record["value"] in proxies and (
					record["name"] not in active_domains or record["value"] in default_proxies
				):
					self.delete_hetzner_record(record["name"], "CNAME", record["value"])
		except Exception:
			log_error("Hetzner DNS Record Error", domain=self.name)

	def update_dns_records_for_sites(
		self, sites: list[str], proxy_server: str, batch_size: int = 500, ttl: int = 600
	):
		if self.generic_dns_provider:
			return

		if self.dns_provider == "Hetzner":
			for site in sites:
				self.upsert_hetzner_record(site, "CNAME", proxy_server, ttl)
			return

		# update records in batches
		for i in range(0, len(sites), batch_size):
			changes = []
			for site in sites[i : i + batch_size]:
				changes.append(
					{
						"Action": "UPSERT",
						"ResourceRecordSet": {
							"Name": site,
							"Type": "CNAME",
							"TTL": ttl,
							"ResourceRecords": [{"Value": proxy_server}],
						},
					}
				)

			self.boto3_client.change_resource_record_sets(
				ChangeBatch={"Changes": changes}, HostedZoneId=self.hosted_zone
			)

	@frappe.whitelist()
	def add_to_proxies(self):
		if not frappe.db.exists(
			"TLS Certificate",
			{
				"domain": self.name,
			},
		):
			frappe.throw("Please obtain a TLS certificate for this domain before adding it to proxy servers.")

		tls_ceritificate: TLSCertificate = frappe.get_doc("TLS Certificate", {"domain": self.name})
		if not (
			tls_ceritificate.certificate
			and tls_ceritificate.private_key
			and tls_ceritificate.intermediate_chain
		):
			frappe.throw(
				"Please obtain a valid TLS certificate for this domain before adding it to proxy servers."
			)

		proxies = frappe.get_all("Proxy Server", {"status": "Active"}, pluck="name")
		for proxy_name in proxies:
			proxy: ProxyServer = frappe.get_doc("Proxy Server", proxy_name)
			is_exist = False
			for domain in proxy.domains:
				if domain.domain == self.name:
					is_exist = True
					break

			if not is_exist:
				proxy.append("domains", {"domain": self.name})
				proxy.save()

			proxy.setup_wildcard_hosts()


def cleanup_cname_records():
	domains = frappe.get_all("Root Domain", pluck="name")
	for domain_name in domains:
		domain = RootDomain("Root Domain", domain_name)
		if domain.generic_dns_provider:
			continue

		domain.remove_unused_cname_records()


@redis_cache(ttl=3600)
def get_domains():
	return frappe.get_all("Root Domain", filters={"enabled": ["=", "1"]}, pluck="name")


def get_matching_domain(domain: str) -> str | None:
	root_domains = get_domains()
	for rd in root_domains:
		if domain == rd or domain.endswith(f".{rd}"):
			return rd
	return None


def normalize_dns_name(name: str) -> str:
	return name.lower().strip(".")


def is_inside_dns_name(name: str, parent: str) -> bool:
	return name == parent or name.endswith("." + parent)
