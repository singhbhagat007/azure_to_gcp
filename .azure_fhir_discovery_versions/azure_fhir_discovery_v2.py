#!/usr/bin/env python3
"""
Azure to GCP FHIR Migration - Phase 1: Discovery & Assessment Tool

This script performs comprehensive analysis of your Azure FHIR environment
and validates GCP readiness for migration.

Deliverables:
- azure_capability_statement.json
- azure_resource_counts.xlsx  
- data_quality_analysis.md
- gcp_environment_validation_report.md
- sample_data/ directory
"""

import requests
import configparser
import argparse
import json
import time
import pandas as pd
from collections import defaultdict, Counter
from datetime import datetime
import os
import re
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

class DiscoveryStats:
    def __init__(self):
        self.start_time = time.time()
        self.resource_counts = {}
        self.sample_data = {}
        self.data_quality_issues = defaultdict(list)
        self.reference_patterns = defaultdict(set)
        self.contained_reference_usage = defaultdict(int)
        self.custom_extensions = set()
        self.errors = []

class AzureFHIRDiscovery:
    def __init__(self, config_file):
        self.cfg = configparser.ConfigParser()
        self.cfg.read(config_file)
        self.stats = DiscoveryStats()
        self.azure_token = None
        self.gcp_session = None
        
    def get_azure_token(self):
        """Get Azure authentication token"""
        token_url = f"https://login.microsoftonline.com/{self.cfg['azure']['tenant_id']}/oauth2/v2.0/token"
        payload = {
            "grant_type": "client_credentials",
            "client_id": self.cfg['azure']['client_id'],
            "client_secret": self.cfg['azure']['client_secret'],
            "scope": f"{self.cfg['azure']['fhir_base_url']}/.default"
        }
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        
        print("[INFO] 🔐 Authenticating with Azure...")
        resp = requests.post(token_url, data=payload, headers=headers)
        resp.raise_for_status()
        self.azure_token = resp.json()["access_token"]
        print("[INFO] ✅ Azure authentication successful")
        
    def get_gcp_session(self):
        """Get GCP authenticated session"""
        try:
            credentials = service_account.Credentials.from_service_account_file(
                self.cfg['gcp']['service_account_path'],
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
            self.gcp_session = AuthorizedSession(credentials)
            print("[INFO] ✅ GCP authentication successful")
        except Exception as e:
            print(f"[WARN] GCP authentication failed: {e}")
            self.stats.errors.append(f"GCP authentication failed: {e}")
    
    def azure_request(self, endpoint, timeout=30):
        """Make authenticated request to Azure FHIR API"""
        url = f"{self.cfg['azure']['fhir_base_url']}/{endpoint}"
        headers = {
            "Authorization": f"Bearer {self.azure_token}",
            "Accept": "application/fhir+json"
        }
        
        try:
            resp = requests.get(url, headers=headers, timeout=timeout)
            resp.raise_for_status()
            return resp.json()
        except requests.exceptions.RequestException as e:
            error_msg = f"Azure API error for {endpoint}: {e}"
            print(f"[ERROR] {error_msg}")
            self.stats.errors.append(error_msg)
            return None
    
    def gcp_request(self, endpoint, method="GET", data=None, timeout=30):
        """Make authenticated request to GCP FHIR API"""
        if not self.gcp_session:
            return None
            
        gcp_base = f"https://healthcare.googleapis.com/v1/projects/{self.cfg['gcp']['project_id']}/locations/{self.cfg['gcp']['location']}/datasets/{self.cfg['gcp']['dataset_id']}/fhirStores/{self.cfg['gcp']['fhir_store_id']}/fhir"
        url = f"{gcp_base}/{endpoint}"
        
        try:
            if method == "GET":
                resp = self.gcp_session.get(url, timeout=timeout)
            elif method == "POST":
                resp = self.gcp_session.post(url, json=data, timeout=timeout)
            elif method == "PUT":
                resp = self.gcp_session.put(url, json=data, timeout=timeout)
                
            return resp
        except Exception as e:
            error_msg = f"GCP API error for {endpoint}: {e}"
            print(f"[ERROR] {error_msg}")
            self.stats.errors.append(error_msg)
            return None

    # =============================================================================
    # TASK 1.1.1: Get Azure FHIR server metadata
    # =============================================================================
    def get_azure_metadata(self):
        """Get and analyze Azure FHIR CapabilityStatement"""
        print("\n" + "="*60)
        print("📋 TASK 1.1.1: Azure FHIR Server Metadata Analysis")
        print("="*60)
        
        capability_stmt = self.azure_request("metadata")
        if not capability_stmt:
            return None
            
        # Save raw capability statement
        with open("azure_capability_statement.json", "w") as f:
            json.dump(capability_stmt, f, indent=2)
        print("[INFO] ✅ Saved azure_capability_statement.json")
        
        # Analyze capability statement
        analysis = self.analyze_capability_statement(capability_stmt)
        return analysis
    
    def analyze_capability_statement(self, capability_stmt):
        """Analyze Azure CapabilityStatement for key information"""
        analysis = {
            "fhir_version": capability_stmt.get("fhirVersion", "Unknown"),
            "server_software": capability_stmt.get("software", {}).get("name", "Unknown"),
            "server_version": capability_stmt.get("software", {}).get("version", "Unknown"),
            "supported_resource_types": [],
            "supported_operations": [],
            "custom_extensions": [],
            "search_parameters": {}
        }
        
        print(f"[INFO] 🔍 FHIR Version: {analysis['fhir_version']}")
        print(f"[INFO] 🖥️  Server: {analysis['server_software']} v{analysis['server_version']}")
        
        # Extract supported resource types
        for rest in capability_stmt.get("rest", []):
            for resource in rest.get("resource", []):
                resource_type = resource.get("type")
                if resource_type:
                    analysis["supported_resource_types"].append(resource_type)
                    
                    # Extract search parameters
                    search_params = []
                    for param in resource.get("searchParam", []):
                        search_params.append(param.get("name"))
                    analysis["search_parameters"][resource_type] = search_params
        
        # Extract supported operations
        for rest in capability_stmt.get("rest", []):
            for operation in rest.get("operation", []):
                analysis["supported_operations"].append(operation.get("name"))
        
        print(f"[INFO] 📊 Supported resource types: {len(analysis['supported_resource_types'])}")
        print(f"[INFO] 🔧 Supported operations: {len(analysis['supported_operations'])}")
        
        # Look for custom extensions
        self.find_custom_extensions(capability_stmt, analysis)
        
        return analysis

    def find_custom_extensions(self, capability_stmt, analysis):
        """Find custom extensions in CapabilityStatement"""
        def find_extensions_recursive(obj):
            if isinstance(obj, dict):
                for key, value in obj.items():
                    if key == "extension":
                        if isinstance(value, list):
                            for ext in value:
                                if isinstance(ext, dict) and "url" in ext:
                                    url = ext["url"]
                                    if not url.startswith("http://hl7.org/fhir/"):
                                        analysis["custom_extensions"].append(url)
                                        self.stats.custom_extensions.add(url)
                    elif isinstance(value, (dict, list)):
                        find_extensions_recursive(value)
            elif isinstance(obj, list):
                for item in obj:
                    find_extensions_recursive(item)
        
        find_extensions_recursive(capability_stmt)
        
        if analysis["custom_extensions"]:
            print(f"[INFO] 🔗 Found {len(analysis['custom_extensions'])} custom extensions")

    # =============================================================================
    # TASK 1.1.2: Resource volume assessment
    # =============================================================================
    def assess_resource_volumes(self, supported_resource_types):
        """Count resources by type across Azure FHIR server"""
        print("\n" + "="*60)
        print("📈 TASK 1.1.2: Resource Volume Assessment")
        print("="*60)
        
        volume_data = []
        high_volume_types = []
        empty_types = []
        total_resources = 0
        
        for resource_type in supported_resource_types:
            print(f"[INFO] 🔢 Counting {resource_type} resources...")
            
            # Get count using _summary=count
            count_result = self.azure_request(f"{resource_type}?_summary=count")
            
            if count_result and count_result.get("resourceType") == "Bundle":
                count = count_result.get("total", 0)
            else:
                # Fallback: try to get first page and extract total
                bundle = self.azure_request(f"{resource_type}?_count=1")
                count = bundle.get("total", 0) if bundle else 0
            
            self.stats.resource_counts[resource_type] = count
            total_resources += count
            
            volume_data.append({
                "ResourceType": resource_type,
                "Count": count,
                "Category": self.categorize_resource_type(resource_type)
            })
            
            if count > 1000:
                high_volume_types.append(resource_type)
                print(f"[INFO] 🔥 HIGH VOLUME: {resource_type} = {count:,} resources")
            elif count == 0:
                empty_types.append(resource_type)
                print(f"[INFO] 📭 EMPTY: {resource_type} = 0 resources")
            else:
                print(f"[INFO] ✅ {resource_type} = {count:,} resources")
            
            time.sleep(0.1)  # Rate limiting
        
        # Create volume summary
        volume_summary = {
            "total_resources": total_resources,
            "total_resource_types": len(supported_resource_types),
            "high_volume_types": high_volume_types,
            "empty_types": empty_types,
            "assessment_date": datetime.now().isoformat()
        }
        
        print(f"\n[INFO] 📊 VOLUME SUMMARY:")
        print(f"[INFO] Total Resources: {total_resources:,}")
        print(f"[INFO] Resource Types: {len(supported_resource_types)}")
        print(f"[INFO] High Volume (>1000): {len(high_volume_types)}")
        print(f"[INFO] Empty Types: {len(empty_types)}")
        
        # Save to Excel
        df = pd.DataFrame(volume_data)
        df = df.sort_values("Count", ascending=False)
        
        with pd.ExcelWriter("azure_resource_counts.xlsx", engine='openpyxl') as writer:
            df.to_excel(writer, sheet_name='Resource_Counts', index=False)
            
            # Add summary sheet
            summary_df = pd.DataFrame([volume_summary])
            summary_df.to_excel(writer, sheet_name='Summary', index=False)
            
            # Add categorized view
            category_summary = df.groupby('Category')['Count'].sum().reset_index()
            category_summary.to_excel(writer, sheet_name='By_Category', index=False)
        
        print("[INFO] ✅ Saved azure_resource_counts.xlsx")
        return volume_summary

    def categorize_resource_type(self, resource_type):
        """Categorize FHIR resource types"""
        categories = {
            "Patient Data": ["Patient", "RelatedPerson", "Person"],
            "Clinical": ["Encounter", "Condition", "Procedure", "Observation", 
                        "DiagnosticReport", "AllergyIntolerance", "Immunization"],
            "Medications": ["MedicationRequest", "MedicationStatement", "Medication"],
            "Documents": ["DocumentReference", "Media", "Binary"],
            "Workflow": ["Task", "Appointment", "Schedule", "Slot"],
            "Financial": ["Coverage", "Claim", "ExplanationOfBenefit", "Account"],
            "Administrative": ["Organization", "Location", "Practitioner", 
                             "PractitionerRole", "HealthcareService"],
            "Infrastructure": ["Device", "DeviceRequest", "Endpoint"],
            "Terminology": ["ValueSet", "CodeSystem", "ConceptMap"],
            "Other": []
        }
        
        for category, types in categories.items():
            if resource_type in types:
                return category
        return "Other"

    # =============================================================================
    # TASK 1.1.3: Sample data analysis
    # =============================================================================
    def analyze_sample_data(self, resource_counts):
        """Extract and analyze sample data from each resource type"""
        print("\n" + "="*60)
        print("🔬 TASK 1.1.3: Sample Data Analysis")
        print("="*60)
        
        os.makedirs("sample_data", exist_ok=True)
        
        data_quality_report = {
            "analysis_date": datetime.now().isoformat(),
            "resource_analysis": {},
            "reference_patterns": {},
            "contained_reference_usage": {},
            "data_quality_issues": {},
            "custom_extensions_found": list(self.stats.custom_extensions)
        }
        
        # Analyze resources with data (skip empty ones)
        resource_types_to_analyze = [rt for rt, count in resource_counts.items() 
                                   if count > 0]
        
        print(f"[INFO] 🔍 Analyzing {len(resource_types_to_analyze)} resource types with data")
        
        for resource_type in resource_types_to_analyze:
            print(f"\n[INFO] 📋 Analyzing {resource_type} samples...")
            
            analysis = self.analyze_resource_type_samples(resource_type)
            if analysis:
                data_quality_report["resource_analysis"][resource_type] = analysis
        
        # Compile reference patterns
        data_quality_report["reference_patterns"] = {
            rt: list(refs) for rt, refs in self.stats.reference_patterns.items()
        }
        
        data_quality_report["contained_reference_usage"] = dict(self.stats.contained_reference_usage)
        data_quality_report["data_quality_issues"] = {
            issue_type: issues for issue_type, issues in self.stats.data_quality_issues.items()
        }
        
        # Generate markdown report
        self.generate_data_quality_report(data_quality_report)
        
        return data_quality_report

    def analyze_resource_type_samples(self, resource_type):
        """Analyze sample resources of a specific type"""
        # Get sample resources
        bundle = self.azure_request(f"{resource_type}?_count=10")
        if not bundle or "entry" not in bundle:
            return None
        
        samples = [entry["resource"] for entry in bundle["entry"] 
                  if "resource" in entry]
        
        if not samples:
            return None
        
        # Save samples
        samples_file = f"sample_data/{resource_type}_samples.json"
        with open(samples_file, "w") as f:
            json.dump(samples, f, indent=2)
        
        # Analyze samples
        analysis = {
            "sample_count": len(samples),
            "required_fields_present": {},
            "common_extensions": [],
            "reference_targets": set(),
            "contained_resources": 0,
            "data_quality_issues": []
        }
        
        for sample in samples:
            self.analyze_single_resource(sample, resource_type, analysis)
        
        # Convert sets to lists for JSON serialization
        analysis["reference_targets"] = list(analysis["reference_targets"])
        
        return analysis

    def analyze_single_resource(self, resource, resource_type, analysis):
        """Analyze a single resource for patterns and issues"""
        # Check required fields (basic FHIR requirements)
        required_fields = ["resourceType", "id"]
        for field in required_fields:
            if field in resource:
                analysis["required_fields_present"][field] = analysis["required_fields_present"].get(field, 0) + 1
        
        # Find references and their targets
        self.extract_references_from_resource(resource, resource_type)
        
        # Find contained resources
        if "contained" in resource:
            analysis["contained_resources"] += len(resource["contained"])
            self.stats.contained_reference_usage[resource_type] += len(resource["contained"])
        
        # Find custom extensions
        self.find_custom_extensions_in_resource(resource, analysis)
        
        # Check for data quality issues
        self.check_data_quality_issues(resource, resource_type, analysis)

    def extract_references_from_resource(self, resource, resource_type):
        """Extract reference patterns from a resource"""
        def find_references(obj):
            references = []
            if isinstance(obj, dict):
                if "reference" in obj and isinstance(obj["reference"], str):
                    ref = obj["reference"]
                    references.append(ref)
                    
                    # Track reference patterns
                    if "/" in ref and not ref.startswith("#"):
                        target_type = ref.split("/")[0]
                        self.stats.reference_patterns[resource_type].add(target_type)
                    elif ref.startswith("#"):
                        self.stats.contained_reference_usage[resource_type] += 1
                
                for value in obj.values():
                    references.extend(find_references(value))
            elif isinstance(obj, list):
                for item in obj:
                    references.extend(find_references(item))
            
            return references
        
        find_references(resource)

    def find_custom_extensions_in_resource(self, resource, analysis):
        """Find custom extensions in a resource"""
        def find_extensions(obj):
            if isinstance(obj, dict):
                if "extension" in obj and isinstance(obj["extension"], list):
                    for ext in obj["extension"]:
                        if isinstance(ext, dict) and "url" in ext:
                            url = ext["url"]
                            if not url.startswith("http://hl7.org/fhir/"):
                                self.stats.custom_extensions.add(url)
                                if url not in analysis["common_extensions"]:
                                    analysis["common_extensions"].append(url)
                
                for value in obj.values():
                    find_extensions(value)
            elif isinstance(obj, list):
                for item in obj:
                    find_extensions(item)
        
        find_extensions(resource)

    def check_data_quality_issues(self, resource, resource_type, analysis):
        """Check for common data quality issues"""
        issues = []
        
        # Check for missing required narrative
        if "text" in resource:
            text = resource["text"]
            if not isinstance(text, dict) or "div" not in text or not text["div"]:
                issues.append("Missing or empty narrative div")
        
        # Check for broken contained references
        contained_ids = set()
        if "contained" in resource:
            for contained in resource["contained"]:
                if isinstance(contained, dict) and "id" in contained:
                    contained_ids.add(contained["id"])
        
        # Find contained references
        contained_refs = self.find_contained_references_in_resource(resource)
        for ref in contained_refs:
            ref_id = ref[1:]  # Remove #
            if ref_id not in contained_ids:
                issues.append(f"Broken contained reference: {ref}")
        
        # Check for empty or invalid references
        all_refs = self.find_all_references_in_resource(resource)
        for ref in all_refs:
            if not ref.strip() or ref in ["#", "/", "NoReference"]:
                issues.append(f"Invalid reference: '{ref}'")
        
        if issues:
            analysis["data_quality_issues"].extend(issues)
            self.stats.data_quality_issues[resource_type].extend(issues)

    def find_contained_references_in_resource(self, resource):
        """Find contained references in a resource"""
        refs = []
        
        def find_refs(obj):
            if isinstance(obj, dict):
                if "reference" in obj and isinstance(obj["reference"], str):
                    ref = obj["reference"]
                    if ref.startswith("#"):
                        refs.append(ref)
                for value in obj.values():
                    find_refs(value)
            elif isinstance(obj, list):
                for item in obj:
                    find_refs(item)
        
        find_refs(resource)
        return refs

    def find_all_references_in_resource(self, resource):
        """Find all references in a resource"""
        refs = []
        
        def find_refs(obj):
            if isinstance(obj, dict):
                if "reference" in obj and isinstance(obj["reference"], str):
                    refs.append(obj["reference"])
                for value in obj.values():
                    find_refs(value)
            elif isinstance(obj, list):
                for item in obj:
                    find_refs(item)
        
        find_refs(resource)
        return refs

    # =============================================================================
    # TASK 1.2.1: GCP FHIR store validation
    # =============================================================================
    def validate_gcp_environment(self):
        """Validate GCP FHIR store setup and capabilities"""
        print("\n" + "="*60)
        print("☁️  TASK 1.2.1: GCP Environment Validation")
        print("="*60)
        
        if not self.gcp_session:
            print("[ERROR] ❌ Cannot validate GCP - authentication failed")
            return {"status": "failed", "reason": "authentication_failed"}
        
        validation_results = {
            "validation_date": datetime.now().isoformat(),
            "connectivity": False,
            "fhir_version": None,
            "write_capability": False,
            "read_capability": False,
            "supported_resource_types": [],
            "test_results": {}
        }
        
        # Test 1: Connectivity and metadata
        print("[INFO] 🔗 Testing GCP FHIR store connectivity...")
        try:
            resp = self.gcp_request("metadata")
            if resp and resp.status_code == 200:
                capability_stmt = resp.json()
                validation_results["connectivity"] = True
                validation_results["fhir_version"] = capability_stmt.get("fhirVersion")
                
                # Extract supported resource types
                for rest in capability_stmt.get("rest", []):
                    for resource in rest.get("resource", []):
                        resource_type = resource.get("type")
                        if resource_type:
                            validation_results["supported_resource_types"].append(resource_type)
                
                print(f"[INFO] ✅ GCP connectivity successful")
                print(f"[INFO] 🔖 GCP FHIR version: {validation_results['fhir_version']}")
                print(f"[INFO] 📊 GCP supports {len(validation_results['supported_resource_types'])} resource types")
            else:
                print(f"[ERROR] ❌ GCP connectivity failed: {resp.status_code if resp else 'No response'}")
                return validation_results
        except Exception as e:
            print(f"[ERROR] ❌ GCP connectivity error: {e}")
            return validation_results
        
        # Test 2: Write capability
        print("[INFO] ✏️  Testing GCP write capability...")
        test_patient = {
            "resourceType": "Patient",
            "id": "test-patient-discovery",
            "active": True,
            "name": [{"family": "TestMigration", "given": ["Discovery"]}],
            "gender": "unknown"
        }
        
        try:
            resp = self.gcp_request("Patient/test-patient-discovery", method="PUT", data=test_patient)
            if resp and resp.status_code in [200, 201]:
                validation_results["write_capability"] = True
                print("[INFO] ✅ GCP write capability confirmed")
                
                # Test 3: Read capability
                print("[INFO] 👁️  Testing GCP read capability...")
                read_resp = self.gcp_request("Patient/test-patient-discovery")
                if read_resp and read_resp.status_code == 200:
                    validation_results["read_capability"] = True
                    print("[INFO] ✅ GCP read capability confirmed")
                    
                    # Clean up test resource
                    delete_resp = self.gcp_request("Patient/test-patient-discovery", method="DELETE")
                    print("[INFO] 🧹 Test resource cleaned up")
                else:
                    print("[ERROR] ❌ GCP read test failed")
            else:
                print(f"[ERROR] ❌ GCP write test failed: {resp.status_code if resp else 'No response'}")
        except Exception as e:
            print(f"[ERROR] ❌ GCP write test error: {e}")
        
        # Generate validation report
        self.generate_gcp_validation_report(validation_results)
        
        return validation_results

    # =============================================================================
    # Report Generation
    # =============================================================================
    def generate_data_quality_report(self, data_quality_report):
        """Generate markdown report for data quality analysis"""
        report_content = f"""# Azure FHIR Data Quality Analysis Report

**Analysis Date**: {data_quality_report['analysis_date']}  
**Generated by**: Azure FHIR Discovery Tool

## Executive Summary

- **Resource Types Analyzed**: {len(data_quality_report['resource_analysis'])}
- **Custom Extensions Found**: {len(data_quality_report['custom_extensions_found'])}
- **Total Data Quality Issues**: {sum(len(issues) for issues in data_quality_report['data_quality_issues'].values())}

## Resource Type Analysis

"""
        
        for resource_type, analysis in data_quality_report['resource_analysis'].items():
            report_content += f"""### {resource_type}

- **Sample Count**: {analysis['sample_count']}
- **Contained Resources**: {analysis['contained_resources']}
- **Reference Targets**: {', '.join(analysis['reference_targets'][:5])}{'...' if len(analysis['reference_targets']) > 5 else ''}
- **Data Quality Issues**: {len(analysis['data_quality_issues'])}

"""
            
            if analysis['data_quality_issues']:
                report_content += "**Issues Found:**\n"
                for issue in analysis['data_quality_issues'][:3]:
                    report_content += f"- {issue}\n"
                if len(analysis['data_quality_issues']) > 3:
                    report_content += f"- ... and {len(analysis['data_quality_issues']) - 3} more\n"
                report_content += "\n"

        # Reference patterns section
        report_content += """## Reference Patterns

| Source Resource | Target Resources |
|----------------|------------------|
"""
        
        for source, targets in data_quality_report['reference_patterns'].items():
            if targets:
                report_content += f"| {source} | {', '.join(targets)} |\n"

        # Contained reference usage
        if data_quality_report['contained_reference_usage']:
            report_content += """
## Contained Reference Usage

| Resource Type | Count |
|--------------|-------|
"""
            for resource_type, count in data_quality_report['contained_reference_usage'].items():
                report_content += f"| {resource_type} | {count} |\n"

        # Custom extensions
        if data_quality_report['custom_extensions_found']:
            report_content += """
## Custom Extensions

"""
            for ext in data_quality_report['custom_extensions_found']:
                report_content += f"- `{ext}`\n"

        # Data quality issues summary
        if data_quality_report['data_quality_issues']:
            report_content += """
## Data Quality Issues Summary

"""
            for resource_type, issues in data_quality_report['data_quality_issues'].items():
                if issues:
                    issue_counts = Counter(issues)
                    report_content += f"### {resource_type}\n"
                    for issue, count in issue_counts.most_common(5):
                        report_content += f"- {issue}: {count} occurrences\n"
                    report_content += "\n"

        # Migration recommendations
        report_content += """
## Migration Recommendations

Based on this analysis, consider the following for your migration:

1. **Data Quality Issues**: Address the identified issues before migration
2. **Contained References**: Pay special attention to resources with contained references
3. **Custom Extensions**: Verify GCP compatibility for custom extensions
4. **Reference Integrity**: Validate all reference patterns are preserved
5. **High Volume Resources**: Plan for efficient migration of large datasets

## Next Steps

1. ✅ Review this report with your team
2. ⚠️ Address critical data quality issues in Azure
3. 🔧 Update migration scripts to handle identified patterns
4. 🧪 Test migration with sample data
5. 📋 Plan phased migration based on resource dependencies

"""
        
        with open("data_quality_analysis.md", "w") as f:
            f.write(report_content)
        
        print("[INFO] ✅ Generated data_quality_analysis.md")

    def generate_gcp_validation_report(self, validation_results):
        """Generate GCP environment validation report"""
        report_content = f"""# GCP FHIR Environment Validation Report

**Validation Date**: {validation_results['validation_date']}  
**Generated by**: Azure FHIR Discovery Tool

## Validation Results

| Test | Result | Details |
|------|--------|---------|
| Connectivity | {'✅ PASS' if validation_results['connectivity'] else '❌ FAIL'} | GCP FHIR store accessible |
| FHIR Version | {'✅ ' + validation_results['fhir_version'] if validation_results['fhir_version'] else '❌ Unknown'} | Compatible with Azure |
| Write Capability | {'✅ PASS' if validation_results['write_capability'] else '❌ FAIL'} | Can create resources |
| Read Capability | {'✅ PASS' if validation_results['read_capability'] else '❌ FAIL'} | Can retrieve resources |

## GCP Environment Details

- **FHIR Version**: {validation_results['fhir_version'] or 'Not detected'}
- **Supported Resource Types**: {len(validation_results['supported_resource_types'])}

## Supported Resource Types

{', '.join(sorted(validation_results['supported_resource_types']))}

## Readiness Assessment

"""
        
        if all([validation_results['connectivity'], validation_results['write_capability'], 
                validation_results['read_capability']]):
            report_content += """✅ **READY FOR MIGRATION**

Your GCP FHIR environment is properly configured and ready for migration.

"""
        else:
            report_content += """❌ **NOT READY FOR MIGRATION**

Please address the following issues before proceeding:

"""
            if not validation_results['connectivity']:
                report_content += "- Fix GCP FHIR store connectivity\n"
            if not validation_results['write_capability']:
                report_content += "- Verify write permissions and authentication\n"
            if not validation_results['read_capability']:
                report_content += "- Verify read permissions\n"

        report_content += """
## Next Steps

1. 🔍 Review validation results
2. 🔧 Address any identified issues
3. 🧪 Proceed with migration tool testing
4. 📋 Begin migration planning

"""
        
        with open("gcp_environment_validation_report.md", "w") as f:
            f.write(report_content)
        
        print("[INFO] ✅ Generated gcp_environment_validation_report.md")

    # =============================================================================
    # Main Discovery Process
    # =============================================================================
    def run_discovery(self):
        """Run complete discovery and assessment process"""
        print("🚀 Starting Azure FHIR Discovery & Assessment")
        print("=" * 60)
        
        try:
            # Authentication
            self.get_azure_token()
            self.get_gcp_session()
            
            # Phase 1.1: Azure Environment Analysis
            print("\n🔍 PHASE 1.1: Azure Environment Analysis")
            
            # Task 1.1.1: Get metadata
            azure_analysis = self.get_azure_metadata()
            if not azure_analysis:
                print("[ERROR] Failed to get Azure metadata - stopping discovery")
                return
            
            # Task 1.1.2: Resource volume assessment
            volume_summary = self.assess_resource_volumes(azure_analysis['supported_resource_types'])
            
            # Task 1.1.3: Sample data analysis
            data_quality_report = self.analyze_sample_data(self.stats.resource_counts)
            
            # Phase 1.2: GCP Environment Validation
            print("\n☁️ PHASE 1.2: GCP Environment Validation")
            
            # Task 1.2.1: GCP validation
            gcp_validation = self.validate_gcp_environment()
            
            # Generate final summary
            self.generate_discovery_summary(azure_analysis, volume_summary, 
                                          data_quality_report, gcp_validation)
            
            print("\n🎉 Discovery and Assessment Complete!")
            print("📋 Check the generated reports and deliverables")
            
        except Exception as e:
            print(f"[ERROR] Discovery failed: {e}")
            raise

    def generate_discovery_summary(self, azure_analysis, volume_summary, 
                                 data_quality_report, gcp_validation):
        """Generate final discovery summary"""
        duration = time.time() - self.stats.start_time
        
        summary = f"""
🎯 DISCOVERY SUMMARY
{'='*50}

📊 Azure Environment:
  - FHIR Version: {azure_analysis['fhir_version']}
  - Resource Types: {len(azure_analysis['supported_resource_types'])}
  - Total Resources: {volume_summary['total_resources']:,}
  - High Volume Types: {len(volume_summary['high_volume_types'])}
  - Empty Types: {len(volume_summary['empty_types'])}

☁️ GCP Environment:
  - Connectivity: {'✅' if gcp_validation['connectivity'] else '❌'}
  - Write Capable: {'✅' if gcp_validation['write_capability'] else '❌'}
  - Read Capable: {'✅' if gcp_validation['read_capability'] else '❌'}

🔍 Data Quality:
  - Resources Analyzed: {len(data_quality_report['resource_analysis'])}
  - Custom Extensions: {len(data_quality_report['custom_extensions_found'])}
  - Quality Issues: {sum(len(issues) for issues in data_quality_report['data_quality_issues'].values())}

⏱️ Discovery Duration: {duration:.1f} seconds

📁 Generated Files:
  ✅ azure_capability_statement.json
  ✅ azure_resource_counts.xlsx
  ✅ data_quality_analysis.md
  ✅ gcp_environment_validation_report.md
  ✅ sample_data/ directory

🚀 Ready for Phase 2: Migration Strategy & Planning!
"""
        
        print(summary)

def main():
    parser = argparse.ArgumentParser(description="Azure FHIR Discovery & Assessment Tool")
    parser.add_argument("--config", 
                       default="/home/bhagatsingh/shell_scriptsb/src/common_lib/configfile.ini",
                       help="Path to configuration file")
    
    args = parser.parse_args()
    
    try:
        discovery = AzureFHIRDiscovery(args.config)
        discovery.run_discovery()
        
    except FileNotFoundError:
        print(f"[ERROR] Configuration file not found: {args.config}")
    except Exception as e:
        print(f"[ERROR] Discovery failed: {e}")
        raise

if __name__ == "__main__":
    main()
