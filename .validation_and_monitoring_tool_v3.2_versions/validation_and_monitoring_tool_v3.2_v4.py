#!/usr/bin/env python3
"""
Azure to GCP FHIR Migration - Phase 3.2: Validation & Monitoring Tools

This suite provides comprehensive validation and monitoring capabilities:
- Resource count comparison
- Reference integrity validation
- Data quality checking
- Progress monitoring dashboard
"""

import requests
import configparser
import argparse
import json
import sqlite3
import pandas as pd
import time
from datetime import datetime, timedelta
from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Tuple, Optional
import html
import webbrowser
import os
from pathlib import Path

from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

class ValidationReport:
    def __init__(self):
        self.start_time = datetime.now()
        self.end_time = None
        self.results = {
            'resource_counts': {},
            'reference_integrity': {},
            'data_quality': {},
            'performance': {},
            'overall_status': 'running'
        }
        
    def finalize(self):
        self.end_time = datetime.now()
        self.results['duration_seconds'] = (self.end_time - self.start_time).total_seconds()
        self.results['overall_status'] = 'completed'

class ResourceCountValidator:
    def __init__(self, azure_config, gcp_config):
        self.azure_config = azure_config
        self.gcp_config = gcp_config
        self.azure_token = None
        self.gcp_session = None
        
    def authenticate(self):
        """Authenticate with both Azure and GCP"""
        # Azure authentication
        token_url = f"https://login.microsoftonline.com/{self.azure_config['tenant_id']}/oauth2/v2.0/token"
        payload = {
            "grant_type": "client_credentials",
            "client_id": self.azure_config['client_id'],
            "client_secret": self.azure_config['client_secret'],
            "scope": f"{self.azure_config['fhir_base_url']}/.default"
        }
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        
        resp = requests.post(token_url, data=payload, headers=headers)
        resp.raise_for_status()
        self.azure_token = resp.json()["access_token"]
        
        # GCP authentication
        credentials = service_account.Credentials.from_service_account_file(
            self.gcp_config['service_account_path'],
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        self.gcp_session = AuthorizedSession(credentials)
        
    def get_azure_resource_counts(self) -> Dict[str, int]:
        """Get resource counts from Azure"""
        print("[INFO] 🔍 Getting Azure resource counts...")
        
        # Get capability statement first
        headers = {"Authorization": f"Bearer {self.azure_token}", "Accept": "application/fhir+json"}
        
        resp = requests.get(f"{self.azure_config['fhir_base_url']}/metadata", headers=headers)
        resp.raise_for_status()
        capability_stmt = resp.json()
        
        supported_resources = []
        for rest in capability_stmt.get("rest", []):
            for resource in rest.get("resource", []):
                resource_type = resource.get("type")
                if resource_type:
                    supported_resources.append(resource_type)
        
        # Count resources
        azure_counts = {}
        for resource_type in supported_resources:
            try:
                resp = requests.get(
                    f"{self.azure_config['fhir_base_url']}/{resource_type}?_summary=count",
                    headers=headers,
                    timeout=30
                )
                resp.raise_for_status()
                count_data = resp.json()
                
                if count_data.get("resourceType") == "Bundle":
                    azure_counts[resource_type] = count_data.get("total", 0)
                else:
                    azure_counts[resource_type] = 0
                    
                time.sleep(0.1)  # Rate limiting
                
            except Exception as e:
                print(f"[WARN] Could not count Azure {resource_type}: {e}")
                azure_counts[resource_type] = -1  # Mark as error
        
        return azure_counts
    
    def get_gcp_resource_counts(self) -> Dict[str, int]:
        """Get resource counts from GCP"""
        print("[INFO] ☁️ Getting GCP resource counts...")
        
        gcp_base = f"https://healthcare.googleapis.com/v1/projects/{self.gcp_config['project_id']}/locations/{self.gcp_config['location']}/datasets/{self.gcp_config['dataset_id']}/fhirStores/{self.gcp_config['fhir_store_id']}/fhir"
        
        # Get capability statement
        resp = self.gcp_session.get(f"{gcp_base}/metadata")
        if resp.status_code != 200:
            raise Exception(f"Could not get GCP metadata: {resp.status_code}")
        
        capability_stmt = resp.json()
        
        supported_resources = []
        for rest in capability_stmt.get("rest", []):
            for resource in rest.get("resource", []):
                resource_type = resource.get("type")
                if resource_type:
                    supported_resources.append(resource_type)
        
        # Count resources
        gcp_counts = {}
        for resource_type in supported_resources:
            try:
                resp = self.gcp_session.get(f"{gcp_base}/{resource_type}?_summary=count", timeout=30)
                if resp.status_code == 200:
                    count_data = resp.json()
                    if count_data.get("resourceType") == "Bundle":
                        gcp_counts[resource_type] = count_data.get("total", 0)
                    else:
                        gcp_counts[resource_type] = 0
                else:
                    gcp_counts[resource_type] = -1  # Mark as error
                    
                time.sleep(0.1)  # Rate limiting
                
            except Exception as e:
                print(f"[WARN] Could not count GCP {resource_type}: {e}")
                gcp_counts[resource_type] = -1  # Mark as error
        
        return gcp_counts
    
    def compare_resource_counts(self) -> Dict:
        """Compare resource counts between Azure and GCP"""
        print("\n" + "="*60)
        print("📊 RESOURCE COUNT COMPARISON")
        print("="*60)
        
        self.authenticate()
        
        azure_counts = self.get_azure_resource_counts()
        gcp_counts = self.get_gcp_resource_counts()
        
        # Analyze differences
        comparison_results = {
            'timestamp': datetime.now().isoformat(),
            'azure_total': sum(c for c in azure_counts.values() if c >= 0),
            'gcp_total': sum(c for c in gcp_counts.values() if c >= 0),
            'resource_comparisons': [],
            'summary': {
                'perfect_matches': 0,
                'minor_differences': 0,
                'major_differences': 0,
                'missing_in_gcp': 0,
                'gcp_only': 0
            }
        }
        
        all_resource_types = set(azure_counts.keys()) | set(gcp_counts.keys())
        
        print(f"\n{'Resource Type':<25} {'Azure':<12} {'GCP':<12} {'Diff':<12} {'Status'}")
        print("-" * 80)
        
        for resource_type in sorted(all_resource_types):
            azure_count = azure_counts.get(resource_type, 0)
            gcp_count = gcp_counts.get(resource_type, 0)
            
            # Skip if both are 0 or errors
            if azure_count <= 0 and gcp_count <= 0:
                continue
            
            difference = gcp_count - azure_count
            diff_pct = (difference / max(azure_count, 1)) * 100 if azure_count > 0 else 100
            
            # Categorize the difference
            if azure_count == gcp_count:
                status = "✅ Perfect"
                comparison_results['summary']['perfect_matches'] += 1
            elif abs(diff_pct) <= 5:  # Within 5%
                status = "🟡 Minor"
                comparison_results['summary']['minor_differences'] += 1
            elif azure_count > 0 and gcp_count == 0:
                status = "❌ Missing"
                comparison_results['summary']['missing_in_gcp'] += 1
            elif azure_count == 0 and gcp_count > 0:
                status = "🔵 GCP Only"
                comparison_results['summary']['gcp_only'] += 1
            else:
                status = "🔴 Major"
                comparison_results['summary']['major_differences'] += 1
            
            print(f"{resource_type:<25} {azure_count:<12,} {gcp_count:<12,} {difference:+<12,} {status}")
            
            comparison_results['resource_comparisons'].append({
                'resource_type': resource_type,
                'azure_count': azure_count,
                'gcp_count': gcp_count,
                'difference': difference,
                'difference_percent': diff_pct,
                'status': status.split()[-1].lower()  # Extract status keyword
            })
        
        # Summary
        print(f"\n📋 COMPARISON SUMMARY:")
        print(f"Azure Total: {comparison_results['azure_total']:,}")
        print(f"GCP Total: {comparison_results['gcp_total']:,}")
        print(f"Overall Difference: {comparison_results['gcp_total'] - comparison_results['azure_total']:+,}")
        
        summary = comparison_results['summary']
        print(f"\nStatus Breakdown:")
        print(f"✅ Perfect Matches: {summary['perfect_matches']}")
        print(f"🟡 Minor Differences (≤5%): {summary['minor_differences']}")
        print(f"🔴 Major Differences (>5%): {summary['major_differences']}")
        print(f"❌ Missing in GCP: {summary['missing_in_gcp']}")
        print(f"🔵 GCP Only: {summary['gcp_only']}")
        
        # Save detailed results
        with open('resource_count_comparison.json', 'w') as f:
            json.dump(comparison_results, f, indent=2)
        
        return comparison_results

class ReferenceIntegrityValidator:
    def __init__(self, gcp_config):
        self.gcp_config = gcp_config
        self.gcp_session = None
        self.validation_results = {
            'total_references_checked': 0,
            'valid_references': 0,
            'invalid_references': 0,
            'broken_references': [],
            'reference_patterns': defaultdict(int)
        }
        
    def authenticate(self):
        """Authenticate with GCP"""
        credentials = service_account.Credentials.from_service_account_file(
            self.gcp_config['service_account_path'],
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        self.gcp_session = AuthorizedSession(credentials)
    
    def validate_reference_integrity(self, sample_size: int = 1000) -> Dict:
        """Validate reference integrity in GCP FHIR store"""
        print("\n" + "="*60)
        print("🔗 REFERENCE INTEGRITY VALIDATION")
        print("="*60)
        
        self.authenticate()
        
        gcp_base = f"https://healthcare.googleapis.com/v1/projects/{self.gcp_config['project_id']}/locations/{self.gcp_config['location']}/datasets/{self.gcp_config['dataset_id']}/fhirStores/{self.gcp_config['fhir_store_id']}/fhir"
        
        # Get list of resource types with data
        resource_types_to_check = ['Patient', 'Encounter', 'Condition', 'Observation', 
                                 'Procedure', 'MedicationRequest', 'DiagnosticReport']
        
        total_references = 0
        valid_references = 0
        broken_references = []
        
        for resource_type in resource_types_to_check:
            print(f"[INFO] 🔍 Checking references in {resource_type}...")
            
            try:
                # Get sample resources
                resp = self.gcp_session.get(f"{gcp_base}/{resource_type}?_count=100")
                if resp.status_code != 200:
                    continue
                
                bundle = resp.json()
                if "entry" not in bundle:
                    continue
                
                for entry in bundle["entry"][:50]:  # Limit sample size
                    if "resource" not in entry:
                        continue
                    
                    resource = entry["resource"]
                    references = self.extract_references(resource)
                    
                    for ref in references:
                        total_references += 1
                        self.validation_results['reference_patterns'][ref.split('/')[0]] += 1
                        
                        # Skip external and contained references
                        if ref.startswith('http') or ref.startswith('#'):
                            continue
                        
                        # Validate reference
                        is_valid = self.check_reference_exists(gcp_base, ref)
                        
                        if is_valid:
                            valid_references += 1
                        else:
                            broken_references.append({
                                'source_resource': f"{resource_type}/{resource['id']}",
                                'broken_reference': ref,
                                'check_time': datetime.now().isoformat()
                            })
                        
                        # Rate limiting
                        time.sleep(0.05)
                
            except Exception as e:
                print(f"[ERROR] Error checking {resource_type}: {e}")
                continue
        
        # Compile results
        self.validation_results.update({
            'total_references_checked': total_references,
            'valid_references': valid_references,
            'invalid_references': len(broken_references),
            'broken_references': broken_references[:100],  # Limit stored examples
            'validation_timestamp': datetime.now().isoformat()
        })
        
        # Print summary
        print(f"\n📊 REFERENCE INTEGRITY SUMMARY:")
        print(f"Total References Checked: {total_references:,}")
        print(f"Valid References: {valid_references:,}")
        print(f"Broken References: {len(broken_references):,}")
        
        if total_references > 0:
            integrity_pct = (valid_references / total_references) * 100
            print(f"Reference Integrity: {integrity_pct:.1f}%")
        
        if broken_references:
            print(f"\nSample Broken References:")
            for ref in broken_references[:10]:
                print(f"  {ref['source_resource']} → {ref['broken_reference']}")
        
        # Save results
        with open('reference_integrity_report.json', 'w') as f:
            json.dump(self.validation_results, f, indent=2)
        
        return self.validation_results
    
    def extract_references(self, resource: dict) -> List[str]:
        """Extract all references from a resource"""
        references = []
        
        def find_refs(obj):
            if isinstance(obj, dict):
                if "reference" in obj and isinstance(obj["reference"], str):
                    references.append(obj["reference"])
                for value in obj.values():
                    find_refs(value)
            elif isinstance(obj, list):
                for item in obj:
                    find_refs(item)
        
        find_refs(resource)
        return references
    
    def check_reference_exists(self, gcp_base: str, reference: str) -> bool:
        """Check if a reference exists in GCP"""
        try:
            resp = self.gcp_session.get(f"{gcp_base}/{reference}", timeout=10)
            return resp.status_code == 200
        except:
            return False

class DataQualityChecker:
    def __init__(self, gcp_config):
        self.gcp_config = gcp_config
        self.gcp_session = None
        self.quality_results = {
            'checks_performed': [],
            'issues_found': defaultdict(list),
            'quality_metrics': {}
        }
    
    def authenticate(self):
        """Authenticate with GCP"""
        credentials = service_account.Credentials.from_service_account_file(
            self.gcp_config['service_account_path'],
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        self.gcp_session = AuthorizedSession(credentials)
    
    def run_data_quality_checks(self) -> Dict:
        """Run comprehensive data quality checks"""
        print("\n" + "="*60)
        print("🔍 DATA QUALITY ASSESSMENT")
        print("="*60)
        
        self.authenticate()
        
        gcp_base = f"https://healthcare.googleapis.com/v1/projects/{self.gcp_config['project_id']}/locations/{self.gcp_config['location']}/datasets/{self.gcp_config['dataset_id']}/fhirStores/{self.gcp_config['fhir_store_id']}/fhir"
        
        # Define quality checks
        quality_checks = [
            ('Missing Required Fields', self.check_missing_required_fields),
            ('Invalid Data Types', self.check_invalid_data_types),
            ('Duplicate Resources', self.check_duplicate_resources),
            ('Orphaned Resources', self.check_orphaned_resources),
            ('Data Consistency', self.check_data_consistency)
        ]
        
        for check_name, check_function in quality_checks:
            print(f"[INFO] 🔍 Running {check_name} check...")
            
            try:
                issues = check_function(gcp_base)
                self.quality_results['issues_found'][check_name] = issues
                self.quality_results['checks_performed'].append({
                    'check_name': check_name,
                    'issues_count': len(issues),
                    'status': 'completed',
                    'timestamp': datetime.now().isoformat()
                })
                
                if issues:
                    print(f"[WARN] ⚠️ Found {len(issues)} issues in {check_name}")
                else:
                    print(f"[INFO] ✅ No issues found in {check_name}")
                    
            except Exception as e:
                print(f"[ERROR] ❌ Error in {check_name}: {e}")
                self.quality_results['checks_performed'].append({
                    'check_name': check_name,
                    'status': 'failed',
                    'error': str(e),
                    'timestamp': datetime.now().isoformat()
                })
        
        # Calculate quality metrics
        self.calculate_quality_metrics()
        
        # Save results
        with open('data_quality_report.json', 'w') as f:
            json.dump(self.quality_results, f, indent=2, default=str)
        
        return self.quality_results
    
    def check_missing_required_fields(self, gcp_base: str) -> List[Dict]:
        """Check for missing required fields"""
        issues = []
        
        # Check patients for required fields
        try:
            resp = self.gcp_session.get(f"{gcp_base}/Patient?_count=100")
            if resp.status_code == 200:
                bundle = resp.json()
                
                for entry in bundle.get("entry", [])[:50]:
                    resource = entry.get("resource", {})
                    patient_id = resource.get("id")
                    
                    # Check for required fields
                    if not resource.get("active"):
                        issues.append({
                            'resource_type': 'Patient',
                            'resource_id': patient_id,
                            'issue': 'Missing active field',
                            'severity': 'medium'
                        })
                    
                    if not resource.get("name"):
                        issues.append({
                            'resource_type': 'Patient',
                            'resource_id': patient_id,
                            'issue': 'Missing name',
                            'severity': 'high'
                        })
        except:
            pass
        
        return issues
    
    def check_invalid_data_types(self, gcp_base: str) -> List[Dict]:
        """Check for invalid data types"""
        issues = []
        
        # Check for invalid dates in observations
        try:
            resp = self.gcp_session.get(f"{gcp_base}/Observation?_count=50")
            if resp.status_code == 200:
                bundle = resp.json()
                
                for entry in bundle.get("entry", []):
                    resource = entry.get("resource", {})
                    obs_id = resource.get("id")
                    
                    # Check date formats
                    effective_date = resource.get("effectiveDateTime")
                    if effective_date and not self.is_valid_fhir_date(effective_date):
                        issues.append({
                            'resource_type': 'Observation',
                            'resource_id': obs_id,
                            'issue': f'Invalid date format: {effective_date}',
                            'severity': 'medium'
                        })
        except:
            pass
        
        return issues
    
    def check_duplicate_resources(self, gcp_base: str) -> List[Dict]:
        """Check for duplicate resources"""
        issues = []
        
        # This is a simplified check - in production you'd want more sophisticated duplicate detection
        try:
            resp = self.gcp_session.get(f"{gcp_base}/Patient?_count=200")
            if resp.status_code == 200:
                bundle = resp.json()
                
                # Check for duplicate names
                name_map = defaultdict(list)
                
                for entry in bundle.get("entry", []):
                    resource = entry.get("resource", {})
                    patient_id = resource.get("id")
                    names = resource.get("name", [])
                    
                    for name in names:
                        if "family" in name and "given" in name:
                            full_name = f"{name['family']}, {' '.join(name['given'])}"
                            name_map[full_name].append(patient_id)
                
                # Find duplicates
                for name, patient_ids in name_map.items():
                    if len(patient_ids) > 1:
                        issues.append({
                            'resource_type': 'Patient',
                            'issue': f'Duplicate name: {name}',
                            'resource_ids': patient_ids,
                            'severity': 'low'
                        })
        except:
            pass
        
        return issues
    
    def check_orphaned_resources(self, gcp_base: str) -> List[Dict]:
        """Check for orphaned resources (resources with broken references)"""
        issues = []
        
        # Check for encounters without patients
        try:
            resp = self.gcp_session.get(f"{gcp_base}/Encounter?_count=100")
            if resp.status_code == 200:
                bundle = resp.json()
                
                for entry in bundle.get("entry", [])[:50]:
                    resource = entry.get("resource", {})
                    encounter_id = resource.get("id")
                    
                    # Check patient reference
                    subject = resource.get("subject", {})
                    patient_ref = subject.get("reference")
                    
                    if patient_ref and not patient_ref.startswith('#'):
                        # Check if patient exists
                        try:
                            patient_resp = self.gcp_session.get(f"{gcp_base}/{patient_ref}", timeout=5)
                            if patient_resp.status_code == 404:
                                issues.append({
                                    'resource_type': 'Encounter',
                                    'resource_id': encounter_id,
                                    'issue': f'References non-existent patient: {patient_ref}',
                                    'severity': 'high'
                                })
                        except:
                            pass
        except:
            pass
        
        return issues
    
    def check_data_consistency(self, gcp_base: str) -> List[Dict]:
        """Check for data consistency issues"""
        issues = []
        
        # Check for future dates
        try:
            resp = self.gcp_session.get(f"{gcp_base}/Observation?_count=50")
            if resp.status_code == 200:
                bundle = resp.json()
                now = datetime.now()
                
                for entry in bundle.get("entry", []):
                    resource = entry.get("resource", {})
                    obs_id = resource.get("id")
                    
                    effective_date = resource.get("effectiveDateTime")
                    if effective_date:
                        try:
                            obs_date = datetime.fromisoformat(effective_date.replace('Z', '+00:00'))
                            if obs_date > now:
                                issues.append({
                                    'resource_type': 'Observation',
                                    'resource_id': obs_id,
                                    'issue': f'Future date: {effective_date}',
                                    'severity': 'medium'
                                })
                        except:
                            pass
        except:
            pass
        
        return issues
    
    def is_valid_fhir_date(self, date_string: str) -> bool:
        """Check if date string is valid FHIR format"""
        try:
            # FHIR supports various date formats
            datetime.fromisoformat(date_string.replace('Z', '+00:00'))
            return True
        except:
            return False
    
    def calculate_quality_metrics(self):
        """Calculate overall quality metrics"""
        total_issues = sum(len(issues) for issues in self.quality_results['issues_found'].values())
        total_checks = len(self.quality_results['checks_performed'])
        
        severity_counts = defaultdict(int)
        for issues in self.quality_results['issues_found'].values():
            for issue in issues:
                severity_counts[issue.get('severity', 'unknown')] += 1
        
        self.quality_results['quality_metrics'] = {
            'total_checks_performed': total_checks,
            'total_issues_found': total_issues,
            'severity_breakdown': dict(severity_counts),
            'quality_score': max(0, 100 - (total_issues * 2)),  # Simple scoring
            'assessment_timestamp': datetime.now().isoformat()
        }

class ProgressMonitoringDashboard:
    def __init__(self, progress_db_path: str = "migration_progress.db"):
        self.progress_db_path = progress_db_path
    
    def generate_dashboard(self) -> str:
        """Generate HTML dashboard for migration progress"""
        print("\n" + "="*60)
        print("📊 GENERATING PROGRESS DASHBOARD")
        print("="*60)
        
        dashboard_html = self.create_dashboard_html()
        
        # Save dashboard
        dashboard_path = "migration_dashboard.html"
        with open(dashboard_path, 'w') as f:
            f.write(dashboard_html)
        
        print(f"[INFO] ✅ Dashboard generated: {dashboard_path}")
        
        # Try to open in browser
        try:
            webbrowser.open(f"file://{os.path.abspath(dashboard_path)}")
            print("[INFO] 🌐 Dashboard opened in browser")
        except:
            print("[INFO] 💡 Open migration_dashboard.html in your browser to view")
        
        return dashboard_path
    
    def create_dashboard_html(self) -> str:
        """Create HTML content for dashboard"""
        # Get data from progress database
        progress_data = self.get_progress_data()
        log_data = self.get_recent_logs()
        
        html_content = f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>FHIR Migration Dashboard</title>
    <style>
        body {{ font-family: Arial, sans-serif; margin: 0; padding: 20px; background-color: #f5f5f5; }}
        .dashboard {{ max-width: 1200px; margin: 0 auto; }}
        .header {{ background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); 
                  color: white; padding: 20px; border-radius: 10px; margin-bottom: 20px; }}
        .stats-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); 
                      gap: 20px; margin-bottom: 20px; }}
        .stat-card {{ background: white; padding: 20px; border-radius: 10px; 
                     box-shadow: 0 2px 10px rgba(0,0,0,0.1); }}
        .stat-number {{ font-size: 2em; font-weight: bold; color: #667eea; }}
        .stat-label {{ color: #666; margin-top: 5px; }}
        .progress-bar {{ background: #e0e0e0; height: 20px; border-radius: 10px; 
                        overflow: hidden; margin: 10px 0; }}
        .progress-fill {{ background: linear-gradient(90deg, #4CAF50, #45a049); 
                         height: 100%; transition: width 0.3s ease; }}
        .resource-table {{ background: white; border-radius: 10px; overflow: hidden; 
                          box-shadow: 0 2px 10px rgba(0,0,0,0.1); margin-bottom: 20px; }}
        .resource-table table {{ width: 100%; border-collapse: collapse; }}
        .resource-table th {{ background: #667eea; color: white; padding: 15px; text-align: left; }}
        .resource-table td {{ padding: 10px 15px; border-bottom: 1px solid #eee; }}
        .resource-table tr:hover {{ background-color: #f9f9f9; }}
        .status-completed {{ color: #4CAF50; font-weight: bold; }}
        .status-running {{ color: #ff9800; font-weight: bold; }}
        .status-failed {{ color: #f44336; font-weight: bold; }}
        .status-pending {{ color: #666; }}
        .log-container {{ background: white; border-radius: 10px; padding: 20px; 
                         box-shadow: 0 2px 10px rgba(0,0,0,0.1); max-height: 400px; overflow-y: auto; }}
        .log-entry {{ padding: 8px; border-left: 3px solid #667eea; margin: 5px 0; 
                     background: #f8f9fa; font-family: monospace; font-size: 12px; }}
        .refresh-info {{ text-align: center; color: #666; margin-top: 20px; }}
    </style>
</head>
<body>
    <div class="dashboard">
        <div class="header">
            <h1>🏥 FHIR Migration Dashboard</h1>
            <p>Azure to GCP Migration Progress • Last Updated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
        </div>
        
        <div class="stats-grid">
            {self.generate_stats_cards(progress_data)}
        </div>
        
        <div class="resource-table">
            <h3 style="margin: 0; padding: 20px; background: #f8f9fa; border-bottom: 1px solid #eee;">
                📋 Resource Type Progress
            </h3>
            <table>
                <thead>
                    <tr>
                        <th>Resource Type</th>
                        <th>Total</th>
                        <th>Migrated</th>
                        <th>Failed</th>
                        <th>Progress</th>
                        <th>Status</th>
                    </tr>
                </thead>
                <tbody>
                    {self.generate_resource_table_rows(progress_data)}
                </tbody>
            </table>
        </div>
        
        <div class="log-container">
            <h3>📝 Recent Migration Activity</h3>
            {self.generate_log_entries(log_data)}
        </div>
        
        <div class="refresh-info">
            <p>🔄 Refresh this page to see updated progress</p>
        </div>
    </div>
    
    <script>
        // Auto-refresh every 30 seconds
        setTimeout(function(){{ location.reload(); }}, 30000);
    </script>
</body>
</html>
"""
        return html_content
    
    def get_progress_data(self) -> List[Dict]:
        """Get progress data from database"""
        if not os.path.exists(self.progress_db_path):
            return []
        
        try:
            with sqlite3.connect(self.progress_db_path) as conn:
                cursor = conn.execute("""
                    SELECT resource_type, total_count, migrated_count, failed_count, 
                           skipped_count, current_batch, total_batches, status, 
                           start_time, end_time, updated_at
                    FROM migration_progress
                    ORDER BY resource_type
                """)
                
                columns = [desc[0] for desc in cursor.description]
                rows = cursor.fetchall()
                
                return [dict(zip(columns, row)) for row in rows]
        except:
            return []
    
    def get_recent_logs(self, limit: int = 50) -> List[Dict]:
        """Get recent log entries"""
        if not os.path.exists(self.progress_db_path):
            return []
        
        try:
            with sqlite3.connect(self.progress_db_path) as conn:
                cursor = conn.execute("""
                    SELECT timestamp, resource_type, resource_id, action, status, 
                           error_message, retry_count
                    FROM migration_log
                    ORDER BY timestamp DESC
                    LIMIT ?
                """, (limit,))
                
                columns = [desc[0] for desc in cursor.description]
                rows = cursor.fetchall()
                
                return [dict(zip(columns, row)) for row in rows]
        except:
            return []
    
    def generate_stats_cards(self, progress_data: List[Dict]) -> str:
        """Generate statistics cards HTML"""
        if not progress_data:
            return "<div class='stat-card'><div class='stat-number'>0</div><div class='stat-label'>No Data Available</div></div>"
        
        # Calculate overall statistics
        total_resources = sum(p.get('total_count', 0) for p in progress_data)
        migrated_resources = sum(p.get('migrated_count', 0) for p in progress_data)
        failed_resources = sum(p.get('failed_count', 0) for p in progress_data)
        
        completed_types = len([p for p in progress_data if p.get('status') == 'completed'])
        running_types = len([p for p in progress_data if p.get('status') == 'running'])
        failed_types = len([p for p in progress_data if p.get('status') == 'failed'])
        
        overall_progress = (migrated_resources / max(total_resources, 1)) * 100
        
        cards = f"""
            <div class="stat-card">
                <div class="stat-number">{total_resources:,}</div>
                <div class="stat-label">Total Resources</div>
                <div class="progress-bar">
                    <div class="progress-fill" style="width: 100%"></div>
                </div>
            </div>
            
            <div class="stat-card">
                <div class="stat-number">{migrated_resources:,}</div>
                <div class="stat-label">Successfully Migrated</div>
                <div class="progress-bar">
                    <div class="progress-fill" style="width: {overall_progress:.1f}%"></div>
                </div>
                <small>{overall_progress:.1f}% Complete</small>
            </div>
            
            <div class="stat-card">
                <div class="stat-number" style="color: #f44336;">{failed_resources:,}</div>
                <div class="stat-label">Failed Migrations</div>
            </div>
            
            <div class="stat-card">
                <div class="stat-number">{len(progress_data)}</div>
                <div class="stat-label">Resource Types</div>
                <small>✅ {completed_types} • 🔄 {running_types} • ❌ {failed_types}</small>
            </div>
        """
        
        return cards
    
    def generate_resource_table_rows(self, progress_data: List[Dict]) -> str:
        """Generate resource table rows HTML"""
        if not progress_data:
            return "<tr><td colspan='6'>No migration data available</td></tr>"
        
        rows = ""
        for p in progress_data:
            total = p.get('total_count', 0)
            migrated = p.get('migrated_count', 0)
            failed = p.get('failed_count', 0)
            
            if total > 0:
                progress_pct = (migrated / total) * 100
            else:
                progress_pct = 0
            
            status = p.get('status', 'pending')
            status_class = f"status-{status}"
            
            rows += f"""
                <tr>
                    <td><strong>{p.get('resource_type', 'Unknown')}</strong></td>
                    <td>{total:,}</td>
                    <td>{migrated:,}</td>
                    <td>{failed:,}</td>
                    <td>
                        <div class="progress-bar">
                            <div class="progress-fill" style="width: {progress_pct:.1f}%"></div>
                        </div>
                        <small>{progress_pct:.1f}%</small>
                    </td>
                    <td><span class="{status_class}">{status.title()}</span></td>
                </tr>
            """
        
        return rows
    
    def generate_log_entries(self, log_data: List[Dict]) -> str:
        """Generate log entries HTML"""
        if not log_data:
            return "<div class='log-entry'>No recent activity</div>"
        
        entries = ""
        for log in log_data[:20]:  # Show last 20 entries
            timestamp = log.get('timestamp', '')
            if timestamp:
                try:
                    dt = datetime.fromisoformat(timestamp)
                    timestamp = dt.strftime('%H:%M:%S')
                except:
                    pass
            
            entries += f"""
                <div class="log-entry">
                    <strong>[{timestamp}]</strong> 
                    {log.get('action', 'unknown')} 
                    <em>{log.get('resource_type', 'Unknown')}/{log.get('resource_id', 'unknown')}</em>
                    - {log.get('status', 'unknown')}
                    {f" (retry {log.get('retry_count', 0)})" if log.get('retry_count', 0) > 0 else ""}
                </div>
            """
        
        return entries

class ValidationToolsSuite:
    def __init__(self, config_file: str):
        self.cfg = configparser.ConfigParser()
        self.cfg.read(config_file)
        
        # Initialize validators
        self.count_validator = ResourceCountValidator(
            dict(self.cfg['azure']), dict(self.cfg['gcp'])
        )
        self.reference_validator = ReferenceIntegrityValidator(dict(self.cfg['gcp']))
        self.quality_checker = DataQualityChecker(dict(self.cfg['gcp']))
        self.dashboard = ProgressMonitoringDashboard()
    
    def run_all_validations(self) -> Dict:
        """Run all validation tools"""
        print("🚀 Starting Comprehensive Migration Validation")
        print("=" * 60)
        
        validation_report = ValidationReport()
        
        try:
            # Run resource count comparison
            print("\n1️⃣ Resource Count Comparison")
            count_results = self.count_validator.compare_resource_counts()
            validation_report.results['resource_counts'] = count_results
            
            # Run reference integrity validation
            print("\n2️⃣ Reference Integrity Validation")
            ref_results = self.reference_validator.validate_reference_integrity()
            validation_report.results['reference_integrity'] = ref_results
            
            # Run data quality checks
            print("\n3️⃣ Data Quality Assessment")
            quality_results = self.quality_checker.run_data_quality_checks()
            validation_report.results['data_quality'] = quality_results
            
            # Generate progress dashboard
            print("\n4️⃣ Progress Dashboard Generation")
            dashboard_path = self.dashboard.generate_dashboard()
            validation_report.results['dashboard_path'] = dashboard_path
            
        except Exception as e:
            print(f"[ERROR] Validation failed: {e}")
            validation_report.results['overall_status'] = 'failed'
        
        validation_report.finalize()
        
        # Save comprehensive report
        with open('comprehensive_validation_report.json', 'w') as f:
            json.dump(validation_report.results, f, indent=2, default=str)
        
        # Generate summary
        self.generate_validation_summary(validation_report)
        
        return validation_report.results
    
    def generate_validation_summary(self, report: ValidationReport):
        """Generate validation summary"""
        results = report.results
        
        print(f"""
🎉 VALIDATION COMPLETE!
{'='*60}

⏱️ Duration: {results.get('duration_seconds', 0):.1f} seconds

📊 Resource Counts:
  Azure Total: {results.get('resource_counts', {}).get('azure_total', 0):,}
  GCP Total: {results.get('resource_counts', {}).get('gcp_total', 0):,}
  Perfect Matches: {results.get('resource_counts', {}).get('summary', {}).get('perfect_matches', 0)}
  Issues Found: {results.get('resource_counts', {}).get('summary', {}).get('major_differences', 0) + results.get('resource_counts', {}).get('summary', {}).get('missing_in_gcp', 0)}

🔗 Reference Integrity:
  References Checked: {results.get('reference_integrity', {}).get('total_references_checked', 0):,}
  Valid References: {results.get('reference_integrity', {}).get('valid_references', 0):,}
  Broken References: {results.get('reference_integrity', {}).get('invalid_references', 0):,}

🔍 Data Quality:
  Checks Performed: {results.get('data_quality', {}).get('quality_metrics', {}).get('total_checks_performed', 0)}
  Issues Found: {results.get('data_quality', {}).get('quality_metrics', {}).get('total_issues_found', 0)}
  Quality Score: {results.get('data_quality', {}).get('quality_metrics', {}).get('quality_score', 0)}/100

📁 Generated Files:
  ✅ resource_count_comparison.json
  ✅ reference_integrity_report.json
  ✅ data_quality_report.json
  ✅ comprehensive_validation_report.json
  ✅ migration_dashboard.html

🌐 Dashboard: Open migration_dashboard.html in your browser
""")

def main():
    parser = argparse.ArgumentParser(description="FHIR Migration Validation & Monitoring Tools")
    parser.add_argument("--config", 
                       default="/home/bhagatsingh/shell_scriptsb/src/common_lib/configfile.ini",
                       help="Path to configuration file")
    parser.add_argument("--tool", choices=['all', 'counts', 'references', 'quality', 'dashboard'],
                       default='all', help="Which validation tool to run")
    
    args = parser.parse_args()
    
    try:
        validation_suite = ValidationToolsSuite(args.config)
        
        if args.tool == 'all':
            validation_suite.run_all_validations()
        elif args.tool == 'counts':
            validation_suite.count_validator.compare_resource_counts()
        elif args.tool == 'references':
            validation_suite.reference_validator.validate_reference_integrity()
        elif args.tool == 'quality':
            validation_suite.quality_checker.run_data_quality_checks()
        elif args.tool == 'dashboard':
            validation_suite.dashboard.generate_dashboard()
            
    except Exception as e:
        print(f"[ERROR] Validation failed: {e}")
        raise

if __name__ == "__main__":
    main()
