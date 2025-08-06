#!/usr/bin/env python3
"""
Azure to GCP FHIR Migration - Phase 2: Migration Strategy & Planning Tool

This script analyzes Phase 1 discovery results and creates comprehensive
migration strategy, resource sequencing, and risk assessment.

Deliverables:
- migration_strategy.md
- resource_migration_sequence.md  
- risk_assessment.md
- migration_plan.json (machine-readable plan)
"""

import requests
import configparser
import argparse
import json
import time
import pandas as pd
from collections import defaultdict, OrderedDict
from datetime import datetime, timedelta
import os
import math
from dataclasses import dataclass
from typing import List, Dict, Set, Tuple
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

@dataclass
class MigrationApproach:
    name: str
    description: str
    pros: List[str]
    cons: List[str]
    best_for: List[str]
    estimated_duration: str
    complexity: str  # Low, Medium, High
    data_completeness: str  # Excellent, Good, Fair
    risk_level: str  # Low, Medium, High

@dataclass
class ResourceGroup:
    name: str
    resources: List[str]
    priority: int
    dependencies: List[str]
    estimated_duration: str
    batch_size: int
    parallel_processing: bool

@dataclass
class Risk:
    id: str
    title: str
    description: str
    category: str
    probability: str  # Low, Medium, High
    impact: str  # Low, Medium, High
    risk_score: int  # 1-9
    mitigation_strategies: List[str]
    contingency_plans: List[str]
    owner: str
    monitoring_approach: str

class MigrationStrategyPlanner:
    def __init__(self, config_file):
        self.cfg = configparser.ConfigParser()
        self.cfg.read(config_file)
        self.azure_token = None
        self.gcp_session = None
        
        # Load Phase 1 discovery results
        self.discovery_results = self.load_discovery_results()
        self.resource_counts = self.discovery_results.get('resource_counts', {})
        self.total_resources = sum(self.resource_counts.values())
        
        # Initialize strategy analysis
        self.migration_approaches = []
        self.resource_dependencies = {}
        self.migration_sequence = []
        self.risks = []
        
    def load_discovery_results(self):
        """Load results from Phase 1 discovery"""
        results = {
            'resource_counts': {},
            'capability_statement': {},
            'data_quality_issues': {},
            'reference_patterns': {}
        }
        
        try:
            # Load resource counts from Excel
            if os.path.exists("azure_resource_counts.xlsx"):
                df = pd.read_excel("azure_resource_counts.xlsx", sheet_name='Resource_Counts')
                results['resource_counts'] = dict(zip(df['ResourceType'], df['Count']))
                print(f"[INFO] 📊 Loaded resource counts for {len(results['resource_counts'])} types")
            
            # Load capability statement
            if os.path.exists("azure_capability_statement.json"):
                with open("azure_capability_statement.json", "r") as f:
                    results['capability_statement'] = json.load(f)
                print("[INFO] 📋 Loaded Azure capability statement")
            
            # Try to load additional discovery results if available
            if os.path.exists("discovery_results.json"):
                with open("discovery_results.json", "r") as f:
                    additional_results = json.load(f)
                    results.update(additional_results)
                    
        except Exception as e:
            print(f"[WARN] Could not load all discovery results: {e}")
            print("[INFO] Proceeding with available data...")
            
        return results
    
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
    
    def azure_request(self, endpoint, timeout=30):
        """Make authenticated request to Azure FHIR API"""
        url = f"{self.cfg['azure']['fhir_base_url']}/{endpoint}"
        headers = {
            "Authorization": f"Bearer {self.azure_token}",
            "Accept": "application/fhir+json",
            "Prefer": "respond-async"
        }
        
        try:
            resp = requests.post(url, headers=headers, timeout=timeout) if '$export' in endpoint else requests.get(url, headers=headers, timeout=timeout)
            return resp
        except requests.exceptions.RequestException as e:
            print(f"[ERROR] Azure API error for {endpoint}: {e}")
            return None

    # =============================================================================
    # TASK 2.1: Migration Approach Selection
    # =============================================================================
    def evaluate_migration_approaches(self):
        """Evaluate and compare different migration approaches"""
        print("\n" + "="*60)
        print("🎯 TASK 2.1: Migration Approach Evaluation")
        print("="*60)
        
        # Test system-wide export capability
        system_export_capable = self.test_system_export_capability()
        
        # Define migration approaches
        self.migration_approaches = [
            MigrationApproach(
                name="System-Wide Bulk Export",
                description="Use Azure's system-wide $export operation to export all data",
                pros=[
                    "Guaranteed data completeness",
                    "Maintains all relationships",
                    "Single operation for all data",
                    "Follows FHIR bulk data standard",
                    "Minimal risk of missing references"
                ],
                cons=[
                    "Large data volumes to process",
                    "Longer processing time",
                    "All-or-nothing approach",
                    "May hit API limits",
                    "Requires significant storage"
                ],
                best_for=[
                    "Complete organizational migration",
                    "High data integrity requirements",
                    "One-time migration"
                ],
                estimated_duration=self.estimate_duration_system_export(),
                complexity="Medium",
                data_completeness="Excellent",
                risk_level="Low" if system_export_capable else "High"
            ),
            
            MigrationApproach(
                name="Patient-Centric Migration",
                description="Migrate patient by patient using $everything or individual $export",
                pros=[
                    "Complete patient records",
                    "Easier to validate",
                    "Can resume from failures",
                    "Manageable data chunks",
                    "Good for phased migration"
                ],
                cons=[
                    "May miss system-level resources",
                    "Requires patient enumeration",
                    "Potential for duplicates",
                    "More complex orchestration",
                    "Longer overall timeline"
                ],
                best_for=[
                    "Patient data portability",
                    "Phased migrations",
                    "High reliability requirements"
                ],
                estimated_duration=self.estimate_duration_patient_centric(),
                complexity="High",
                data_completeness="Good",
                risk_level="Medium"
            ),
            
            MigrationApproach(
                name="Resource-Type Segmented",
                description="Migrate by resource type in dependency order",
                pros=[
                    "Manageable chunks",
                    "Can prioritize critical data",
                    "Easy progress tracking",
                    "Parallel processing possible",
                    "Clear dependency management"
                ],
                cons=[
                    "Risk of missing cross-references",
                    "Complex dependency resolution",
                    "Multiple API calls required",
                    "Reference integrity challenges",
                    "Requires careful sequencing"
                ],
                best_for=[
                    "Large datasets",
                    "Specific resource migrations",
                    "Performance optimization"
                ],
                estimated_duration=self.estimate_duration_resource_type(),
                complexity="High",
                data_completeness="Fair",
                risk_level="Medium"
            ),
            
            MigrationApproach(
                name="Hybrid Approach",
                description="Combine approaches: system resources first, then patient-centric",
                pros=[
                    "Best of multiple approaches",
                    "Flexible strategy",
                    "Optimized for different data types",
                    "Good error recovery",
                    "Comprehensive coverage"
                ],
                cons=[
                    "Most complex to implement",
                    "Requires multiple tools",
                    "Longer planning phase",
                    "Multiple validation points",
                    "Higher coordination overhead"
                ],
                best_for=[
                    "Large, complex environments",
                    "Mixed requirements",
                    "Maximum data integrity"
                ],
                estimated_duration=self.estimate_duration_hybrid(),
                complexity="High",
                data_completeness="Excellent",
                risk_level="Medium"
            )
        ]
        
        # Determine optimal batch sizes
        self.determine_optimal_batch_sizes()
        
        # Plan for high-volume resource handling
        self.plan_high_volume_handling()
        
        return self.select_recommended_approach()

    def test_system_export_capability(self):
        """Test if Azure supports system-wide $export"""
        print("[INFO] 🧪 Testing Azure system-wide $export capability...")
        
        if not self.azure_token:
            self.get_azure_token()
        
        # Test system export endpoint
        resp = self.azure_request("$export")
        
        if resp:
            if resp.status_code == 202:
                print("[INFO] ✅ System-wide $export supported and initiated")
                # Cancel the export to avoid unnecessary processing
                if "Content-Location" in resp.headers:
                    cancel_url = resp.headers["Content-Location"]
                    # Note: Implement export cancellation if needed
                return True
            elif resp.status_code == 501:
                print("[INFO] ❌ System-wide $export not implemented")
                return False
            else:
                print(f"[INFO] ⚠️ System-wide $export returned {resp.status_code}")
                return False
        else:
            print("[INFO] ❌ Could not test system-wide $export")
            return False

    def estimate_duration_system_export(self):
        """Estimate duration for system-wide export approach"""
        # Base estimation on total resource count
        if self.total_resources < 10000:
            return "2-4 hours"
        elif self.total_resources < 100000:
            return "4-12 hours"
        elif self.total_resources < 500000:
            return "12-24 hours"
        else:
            return "1-3 days"

    def estimate_duration_patient_centric(self):
        """Estimate duration for patient-centric approach"""
        patient_count = self.resource_counts.get('Patient', 0)
        if patient_count == 0:
            return "Unknown (no patients found)"
        
        # Estimate 30 seconds per patient on average
        estimated_seconds = patient_count * 30
        estimated_hours = estimated_seconds / 3600
        
        if estimated_hours < 24:
            return f"{estimated_hours:.1f} hours"
        else:
            return f"{estimated_hours/24:.1f} days"

    def estimate_duration_resource_type(self):
        """Estimate duration for resource-type approach"""
        resource_types = len([rt for rt, count in self.resource_counts.items() if count > 0])
        # Estimate 30 minutes per resource type on average
        estimated_hours = resource_types * 0.5
        
        if estimated_hours < 24:
            return f"{estimated_hours:.1f} hours"
        else:
            return f"{estimated_hours/24:.1f} days"

    def estimate_duration_hybrid(self):
        """Estimate duration for hybrid approach"""
        # Usually 1.5x longer than the longest individual approach
        durations = [
            self.estimate_duration_system_export(),
            self.estimate_duration_patient_centric(),
            self.estimate_duration_resource_type()
        ]
        return "1.5x longest single approach + planning overhead"

    def determine_optimal_batch_sizes(self):
        """Determine optimal batch sizes for different resource types"""
        print("[INFO] 📦 Determining optimal batch sizes...")
        
        self.batch_recommendations = {}
        
        for resource_type, count in self.resource_counts.items():
            if count == 0:
                continue
                
            # Base batch size on resource count and type characteristics
            if resource_type in ['Patient', 'Practitioner', 'Organization']:
                # Master data - smaller batches for safety
                batch_size = min(50, max(10, count // 20))
            elif resource_type in ['Observation', 'DiagnosticReport']:
                # High-volume clinical data - larger batches
                batch_size = min(500, max(100, count // 10))
            elif resource_type in ['DocumentReference', 'Media', 'Binary']:
                # Document data - very small batches due to size
                batch_size = min(20, max(5, count // 50))
            else:
                # Default sizing
                batch_size = min(100, max(25, count // 15))
            
            estimated_batches = math.ceil(count / batch_size)
            
            self.batch_recommendations[resource_type] = {
                'batch_size': batch_size,
                'estimated_batches': estimated_batches,
                'estimated_duration_hours': estimated_batches * 0.1  # 6 minutes per batch
            }
        
        print(f"[INFO] ✅ Batch size recommendations calculated for {len(self.batch_recommendations)} resource types")

    def plan_high_volume_handling(self):
        """Plan strategies for high-volume resource types"""
        print("[INFO] 🚀 Planning high-volume resource handling...")
        
        # Identify high-volume resources (>1000 resources)
        high_volume_resources = {rt: count for rt, count in self.resource_counts.items() 
                               if count > 1000}
        
        self.high_volume_strategies = {}
        
        for resource_type, count in high_volume_resources.items():
            strategies = []
            
            if count > 10000:
                strategies.extend([
                    "Use parallel processing with multiple threads",
                    "Implement progressive backoff on rate limits",
                    "Consider time-based chunking (by date ranges)",
                    "Monitor memory usage during processing"
                ])
            elif count > 5000:
                strategies.extend([
                    "Use larger batch sizes",
                    "Implement retry logic with exponential backoff",
                    "Monitor API rate limits carefully"
                ])
            else:
                strategies.extend([
                    "Standard batch processing",
                    "Monitor for rate limiting"
                ])
            
            # Add resource-specific strategies
            if resource_type == 'Observation':
                strategies.append("Consider grouping by patient or encounter")
            elif resource_type == 'DocumentReference':
                strategies.append("Handle binary attachments separately")
            elif resource_type == 'DiagnosticReport':
                strategies.append("Process contained resources carefully")
            
            self.high_volume_strategies[resource_type] = {
                'count': count,
                'strategies': strategies,
                'estimated_duration': self.batch_recommendations.get(resource_type, {}).get('estimated_duration_hours', 'Unknown')
            }
        
        print(f"[INFO] ✅ High-volume handling planned for {len(high_volume_resources)} resource types")

    def select_recommended_approach(self):
        """Select and document recommended migration approach"""
        print("[INFO] 🎯 Selecting recommended migration approach...")
        
        # Scoring algorithm
        scores = {}
        
        for approach in self.migration_approaches:
            score = 0
            
            # Data completeness weight (40%)
            if approach.data_completeness == "Excellent":
                score += 40
            elif approach.data_completeness == "Good":
                score += 30
            elif approach.data_completeness == "Fair":
                score += 15
            
            # Risk level weight (30%)
            if approach.risk_level == "Low":
                score += 30
            elif approach.risk_level == "Medium":
                score += 20
            elif approach.risk_level == "High":
                score += 5
            
            # Complexity weight (20%)
            if approach.complexity == "Low":
                score += 20
            elif approach.complexity == "Medium":
                score += 15
            elif approach.complexity == "High":
                score += 10
            
            # Volume appropriateness (10%)
            if self.total_resources > 50000 and "bulk" in approach.name.lower():
                score += 10
            elif self.total_resources < 10000 and "patient" in approach.name.lower():
                score += 10
            else:
                score += 5
            
            scores[approach.name] = score
        
        # Select highest scoring approach
        recommended_approach = max(scores, key=scores.get)
        
        print(f"[INFO] ✅ Recommended approach: {recommended_approach}")
        print(f"[INFO] 📊 Approach scores: {scores}")
        
        return recommended_approach, scores

    # =============================================================================
    # TASK 2.2: Resource Migration Prioritization
    # =============================================================================
    def create_resource_migration_sequence(self):
        """Create detailed resource migration sequence based on dependencies"""
        print("\n" + "="*60)
        print("📋 TASK 2.2: Resource Migration Prioritization")
        print("="*60)
        
        # Define FHIR resource dependencies
        self.analyze_resource_dependencies()
        
        # Create migration groups
        migration_groups = self.create_migration_groups()
        
        # Optimize sequence for parallel processing
        optimized_sequence = self.optimize_migration_sequence(migration_groups)
        
        return optimized_sequence

    def analyze_resource_dependencies(self):
        """Analyze FHIR resource dependencies"""
        print("[INFO] 🔍 Analyzing resource dependencies...")
        
        # Define known FHIR resource dependencies
        self.resource_dependencies = {
            # Foundation/Infrastructure (Priority 1)
            'Organization': [],
            'Location': ['Organization'],
            'Practitioner': [],
            'PractitionerRole': ['Practitioner', 'Organization', 'Location'],
            'HealthcareService': ['Organization', 'Location'],
            'Endpoint': ['Organization'],
            
            # Terminology (Priority 1)
            'ValueSet': [],
            'CodeSystem': [],
            'ConceptMap': ['ValueSet', 'CodeSystem'],
            
            # Device/Infrastructure (Priority 2)
            'Device': ['Organization'],
            'Substance': [],
            'Medication': ['Organization'],
            
            # Patient Data (Priority 3)
            'Patient': ['Organization'],
            'RelatedPerson': ['Patient'],
            'Person': ['Patient', 'RelatedPerson'],
            
            # Financial/Administrative (Priority 4)
            'Coverage': ['Patient', 'Organization'],
            'Account': ['Patient', 'Organization'],
            
            # Clinical Context (Priority 5)
            'EpisodeOfCare': ['Patient', 'Organization'],
            'Encounter': ['Patient', 'Practitioner', 'PractitionerRole', 'Location', 'Organization', 'EpisodeOfCare'],
            
            # Clinical Data (Priority 6)
            'Condition': ['Patient', 'Encounter', 'Practitioner'],
            'Procedure': ['Patient', 'Encounter', 'Practitioner', 'Location'],
            'Observation': ['Patient', 'Encounter', 'Practitioner', 'Device'],
            'DiagnosticReport': ['Patient', 'Encounter', 'Practitioner', 'Observation'],
            'Specimen': ['Patient', 'Practitioner'],
            'AllergyIntolerance': ['Patient', 'Encounter', 'Practitioner'],
            'Immunization': ['Patient', 'Encounter', 'Practitioner', 'Location'],
            'MedicationRequest': ['Patient', 'Encounter', 'Practitioner', 'Medication'],
            'MedicationStatement': ['Patient', 'Practitioner', 'Medication'],
            'MedicationAdministration': ['Patient', 'Encounter', 'Practitioner', 'Medication'],
            
            # Care Planning (Priority 7)
            'CarePlan': ['Patient', 'Encounter', 'Practitioner', 'Condition'],
            'Goal': ['Patient', 'Practitioner'],
            'ServiceRequest': ['Patient', 'Encounter', 'Practitioner'],
            'DeviceRequest': ['Patient', 'Encounter', 'Practitioner', 'Device'],
            
            # Documents and Media (Priority 8)
            'DocumentReference': ['Patient', 'Encounter', 'Practitioner'],
            'Media': ['Patient', 'Encounter', 'Practitioner', 'Device'],
            'Binary': [],
            
            # Workflow (Priority 9)
            'Task': ['Patient', 'Practitioner', 'Organization'],
            'Appointment': ['Patient', 'Practitioner', 'Location', 'HealthcareService'],
            'AppointmentResponse': ['Appointment', 'Patient', 'Practitioner'],
            'Schedule': ['Practitioner', 'PractitionerRole', 'HealthcareService', 'Location'],
            'Slot': ['Schedule'],
            
            # Family/Social History (Priority 6)
            'FamilyMemberHistory': ['Patient'],
            
            # Financial Claims (Priority 10)
            'Claim': ['Patient', 'Practitioner', 'Organization', 'Coverage'],
            'ClaimResponse': ['Claim'],
            'ExplanationOfBenefit': ['Patient', 'Practitioner', 'Organization', 'Coverage'],
            
            # Audit and Provenance (Priority 11)
            'AuditEvent': [],
            'Provenance': []
        }
        
        print(f"[INFO] ✅ Analyzed dependencies for {len(self.resource_dependencies)} resource types")

    def create_migration_groups(self):
        """Create logical migration groups based on dependencies and data"""
        print("[INFO] 📦 Creating migration groups...")
        
        # Only include resource types that have data
        available_resources = [rt for rt in self.resource_counts.keys() 
                             if self.resource_counts[rt] > 0]
        
        migration_groups = [
            ResourceGroup(
                name="Foundation Data",
                resources=[rt for rt in ['Organization', 'Location', 'Practitioner', 'PractitionerRole', 
                          'HealthcareService', 'Endpoint'] if rt in available_resources],
                priority=1,
                dependencies=[],
                estimated_duration="2-4 hours",
                batch_size=50,
                parallel_processing=False
            ),
            
            ResourceGroup(
                name="Terminology & Reference Data",
                resources=[rt for rt in ['ValueSet', 'CodeSystem', 'ConceptMap', 'Device', 'Substance', 
                          'Medication'] if rt in available_resources],
                priority=1,
                dependencies=[],
                estimated_duration="1-2 hours",
                batch_size=100,
                parallel_processing=True
            ),
            
            ResourceGroup(
                name="Patient Demographics",
                resources=[rt for rt in ['Patient', 'RelatedPerson', 'Person'] if rt in available_resources],
                priority=3,
                dependencies=["Foundation Data"],
                estimated_duration="2-6 hours",
                batch_size=100,
                parallel_processing=True
            ),
            
            ResourceGroup(
                name="Financial & Administrative",
                resources=[rt for rt in ['Coverage', 'Account', 'EpisodeOfCare'] if rt in available_resources],
                priority=4,
                dependencies=["Foundation Data", "Patient Demographics"],
                estimated_duration="1-3 hours",
                batch_size=200,
                parallel_processing=True
            ),
            
            ResourceGroup(
                name="Clinical Context",
                resources=[rt for rt in ['Encounter'] if rt in available_resources],
                priority=5,
                dependencies=["Foundation Data", "Patient Demographics", "Financial & Administrative"],
                estimated_duration="4-12 hours",
                batch_size=500,
                parallel_processing=True
            ),
            
            ResourceGroup(
                name="Core Clinical Data",
                resources=[rt for rt in ['Condition', 'Procedure', 'Observation', 'DiagnosticReport', 
                          'Specimen', 'AllergyIntolerance', 'Immunization'] if rt in available_resources],
                priority=6,
                dependencies=["Clinical Context"],
                estimated_duration="8-24 hours",
                batch_size=500,
                parallel_processing=True
            ),
            
            ResourceGroup(
                name="Medications",
                resources=[rt for rt in ['MedicationRequest', 'MedicationStatement', 
                          'MedicationAdministration'] if rt in available_resources],
                priority=6,
                dependencies=["Clinical Context", "Terminology & Reference Data"],
                estimated_duration="2-8 hours",
                batch_size=300,
                parallel_processing=True
            ),
            
            ResourceGroup(
                name="Care Planning",
                resources=[rt for rt in ['CarePlan', 'Goal', 'ServiceRequest', 
                          'DeviceRequest'] if rt in available_resources],
                priority=7,
                dependencies=["Core Clinical Data"],
                estimated_duration="2-6 hours",
                batch_size=200,
                parallel_processing=True
            ),
            
            ResourceGroup(
                name="Family & Social History",
                resources=[rt for rt in ['FamilyMemberHistory'] if rt in available_resources],
                priority=6,
                dependencies=["Patient Demographics"],
                estimated_duration="1-2 hours",
                batch_size=100,
                parallel_processing=True
            ),
            
            ResourceGroup(
                name="Documents & Media",
                resources=[rt for rt in ['DocumentReference', 'Media', 'Binary'] if rt in available_resources],
                priority=8,
                dependencies=["Clinical Context"],
                estimated_duration="4-12 hours",
                batch_size=50,
                parallel_processing=False  # Large files
            ),
            
            ResourceGroup(
                name="Workflow & Scheduling",
                resources=[rt for rt in ['Task', 'Appointment', 'AppointmentResponse', 'Schedule', 
                          'Slot'] if rt in available_resources],
                priority=9,
                dependencies=["Foundation Data", "Patient Demographics"],
                estimated_duration="2-4 hours",
                batch_size=200,
                parallel_processing=True
            ),
            
            ResourceGroup(
                name="Financial Claims",
                resources=[rt for rt in ['Claim', 'ClaimResponse', 'ExplanationOfBenefit'] if rt in available_resources],
                priority=10,
                dependencies=["Financial & Administrative", "Core Clinical Data"],
                estimated_duration="2-6 hours",
                batch_size=100,
                parallel_processing=True
            ),
            
            ResourceGroup(
                name="Audit & Compliance",
                resources=[rt for rt in ['AuditEvent', 'Provenance'] if rt in available_resources],
                priority=11,
                dependencies=["Core Clinical Data"],
                estimated_duration="1-2 hours",
                batch_size=500,
                parallel_processing=True
            )
        ]
        
        # Filter out empty groups
        migration_groups = [group for group in migration_groups if group.resources]
        
        # Update resource counts for each group
        for group in migration_groups:
            group_count = sum(self.resource_counts.get(rt, 0) for rt in group.resources)
            print(f"[INFO] 📊 {group.name}: {len(group.resources)} types, {group_count:,} resources")
        
        print(f"[INFO] ✅ Created {len(migration_groups)} migration groups")
        return migration_groups

    def optimize_migration_sequence(self, migration_groups):
        """Optimize migration sequence for efficiency and safety"""
        print("[INFO] ⚡ Optimizing migration sequence...")
        
        # Sort groups by priority
        sorted_groups = sorted(migration_groups, key=lambda g: g.priority)
        
        # Identify parallel processing opportunities
        optimized_sequence = []
        
        for group in sorted_groups:
            # Calculate actual resource counts for the group
            group_resources = []
            for resource_type in group.resources:
                count = self.resource_counts.get(resource_type, 0)
                if count > 0:
                    group_resources.append({
                        'resource_type': resource_type,
                        'count': count,
                        'estimated_batches': math.ceil(count / group.batch_size),
                        'estimated_hours': (count / group.batch_size) * 0.1  # 6 minutes per batch
                    })
            
            if group_resources:
                optimized_group = {
                    'group_name': group.name,
                    'priority': group.priority,
                    'dependencies': group.dependencies,
                    'resources': group_resources,
                    'total_resources': sum(r['count'] for r in group_resources),
                    'estimated_duration': group.estimated_duration,
                    'parallel_processing': group.parallel_processing,
                    'batch_size': group.batch_size
                }
                optimized_sequence.append(optimized_group)
        
        print(f"[INFO] ✅ Optimized sequence created with {len(optimized_sequence)} groups")
        return optimized_sequence

    # =============================================================================
    # TASK 2.3: Risk Assessment & Mitigation
    # =============================================================================
    def conduct_risk_assessment(self):
        """Conduct comprehensive risk assessment for migration"""
        print("\n" + "="*60)
        print("⚠️  TASK 2.3: Risk Assessment & Mitigation")
        print("="*60)
        
        # Define comprehensive risk register
        self.risks = [
            Risk(
                id="RISK-001",
                title="Data Loss During Migration",
                description="Critical patient data could be lost or corrupted during the migration process",
                category="Data Integrity",
                probability="Medium",
                impact="High",
                risk_score=6,
                mitigation_strategies=[
                    "Implement comprehensive backup procedures before migration",
                    "Use multi-pass validation to verify data integrity",
                    "Implement atomic transactions where possible",
                    "Create detailed audit trails for all operations",
                    "Test migration process with sample data first"
                ],
                contingency_plans=[
                    "Immediate rollback to Azure if critical data loss detected",
                    "Manual data recovery from backup systems",
                    "Patient-by-patient data verification and restoration"
                ],
                owner="Migration Team Lead",
                monitoring_approach="Automated resource count comparison + manual sampling"
            ),
            
            Risk(
                id="RISK-002",
                title="Reference Integrity Failure",
                description="FHIR resource references could become broken during migration",
                category="Data Integrity",
                probability="High",
                impact="Medium",
                risk_score=6,
                mitigation_strategies=[
                    "Implement dependency-aware migration sequencing",
                    "Use reference validation before and after migration",
                    "Implement reference fixing algorithms",
                    "Create reference integrity test suite",
                    "Use contained resources where appropriate"
                ],
                contingency_plans=[
                    "Reference repair utilities",
                    "Re-migration of affected resources",
                    "Manual reference correction for critical cases"
                ],
                owner="Data Architect",
                monitoring_approach="Automated reference integrity checks after each batch"
            ),
            
            Risk(
                id="RISK-003",
                title="API Rate Limiting",
                description="Azure or GCP API rate limits could significantly slow migration",
                category="Performance",
                probability="High",
                impact="Medium",
                risk_score=6,
                mitigation_strategies=[
                    "Implement exponential backoff retry logic",
                    "Monitor API usage and adjust batch sizes dynamically",
                    "Use bulk operations where available",
                    "Distribute load across multiple time windows",
                    "Negotiate higher rate limits with cloud providers"
                ],
                contingency_plans=[
                    "Reduce batch sizes and increase delay between requests",
                    "Implement circuit breaker patterns",
                    "Split migration across multiple days/weeks"
                ],
                owner="DevOps Engineer",
                monitoring_approach="Real-time API rate limit monitoring and alerting"
            ),
            
            Risk(
                id="RISK-004",
                title="Extended System Downtime",
                description="Migration could take longer than planned, extending system unavailability",
                category="Availability",
                probability="Medium",
                impact="High",
                risk_score=6,
                mitigation_strategies=[
                    "Implement phased migration approach",
                    "Maintain read-only access to Azure during migration",
                    "Use blue-green deployment strategies",
                    "Plan migration during low-usage periods",
                    "Prepare rollback procedures"
                ],
                contingency_plans=[
                    "Switch back to Azure for critical operations",
                    "Implement temporary dual-system operation",
                    "Extend maintenance windows as needed"
                ],
                owner="Operations Manager",
                monitoring_approach="Migration progress tracking with time-based alerts"
            ),
            
            Risk(
                id="RISK-005",
                title="Authentication/Authorization Failure",
                description="Loss of access to Azure or GCP systems during migration",
                category="Security",
                probability="Low",
                impact="High",
                risk_score=3,
                mitigation_strategies=[
                    "Use long-lived service account credentials",
                    "Implement credential refresh mechanisms",
                    "Maintain backup authentication methods",
                    "Monitor credential expiration dates",
                    "Test authentication before migration starts"
                ],
                contingency_plans=[
                    "Emergency credential renewal procedures",
                    "Alternative authentication methods",
                    "Manual intervention protocols"
                ],
                owner="Security Team",
                monitoring_approach="Continuous authentication health checks"
            ),
            
            Risk(
                id="RISK-006",
                title="Data Volume Underestimation",
                description="Actual data volume could be significantly larger than estimated",
                category="Planning",
                probability="Medium",
                impact="Medium",
                risk_score=4,
                mitigation_strategies=[
                    "Perform comprehensive data volume analysis",
                    "Add 50% buffer to time estimates",
                    "Monitor storage and bandwidth usage",
                    "Plan for scalable infrastructure",
                    "Regular progress reviews and re-estimation"
                ],
                contingency_plans=[
                    "Increase infrastructure allocation",
                    "Extend migration timeline",
                    "Prioritize critical data first"
                ],
                owner="Project Manager",
                monitoring_approach="Real-time data volume tracking vs estimates"
            ),
            
            Risk(
                id="RISK-007",
                title="Compliance and Audit Failure",
                description="Migration process could fail regulatory compliance requirements",
                category="Compliance",
                probability="Low",
                impact="High",
                risk_score=3,
                mitigation_strategies=[
                    "Implement comprehensive audit logging",
                    "Ensure HIPAA compliance throughout process",
                    "Document all data handling procedures",
                    "Validate GCP security configurations",
                    "Conduct compliance review before go-live"
                ],
                contingency_plans=[
                    "Emergency compliance remediation procedures",
                    "Rollback to compliant state",
                    "Engage compliance consultants"
                ],
                owner="Compliance Officer",
                monitoring_approach="Continuous compliance monitoring and reporting"
            ),
            
            Risk(
                id="RISK-008",
                title="Performance Degradation",
                description="GCP system could perform worse than Azure after migration",
                category="Performance",
                probability="Medium",
                impact="Medium",
                risk_score=4,
                mitigation_strategies=[
                    "Conduct performance testing before go-live",
                    "Optimize GCP configuration for workload",
                    "Monitor performance metrics continuously",
                    "Plan for performance tuning period",
                    "Benchmark critical operations"
                ],
                contingency_plans=[
                    "Performance optimization sprint",
                    "Infrastructure scaling",
                    "Temporary dual-system operation"
                ],
                owner="Performance Engineer",
                monitoring_approach="Real-time performance monitoring with SLA tracking"
            )
        ]
        
        # Calculate overall risk profile
        self.calculate_risk_profile()
        
        return self.risks

    def calculate_risk_profile(self):
        """Calculate overall risk profile for the migration"""
        print("[INFO] 📊 Calculating overall risk profile...")
        
        total_risks = len(self.risks)
        high_risks = len([r for r in self.risks if r.risk_score >= 6])
        medium_risks = len([r for r in self.risks if 3 <= r.risk_score <= 5])
        low_risks = len([r for r in self.risks if r.risk_score < 3])
        
        average_risk_score = sum(r.risk_score for r in self.risks) / total_risks
        
        print(f"[INFO] 📈 Risk Profile:")
        print(f"[INFO]   High Risk (6-9): {high_risks} risks")
        print(f"[INFO]   Medium Risk (3-5): {medium_risks} risks")
        print(f"[INFO]   Low Risk (1-2): {low_risks} risks")
        print(f"[INFO]   Average Risk Score: {average_risk_score:.1f}")
        
        self.risk_profile = {
            'total_risks': total_risks,
            'high_risks': high_risks,
            'medium_risks': medium_risks,
            'low_risks': low_risks,
            'average_risk_score': average_risk_score,
            'overall_risk_level': 'High' if average_risk_score >= 6 else 'Medium' if average_risk_score >= 3 else 'Low'
        }

    # =============================================================================
    # Report Generation
    # =============================================================================
    def generate_migration_strategy_report(self, recommended_approach, approach_scores):
        """Generate comprehensive migration strategy report"""
        print("[INFO] 📝 Generating migration strategy report...")
        
        report_content = f"""# Migration Strategy Report

**Generated**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  
**Phase**: 2.1 - Migration Approach Selection  
**Total Resources**: {self.total_resources:,}

## Executive Summary

Based on comprehensive analysis of your Azure FHIR environment containing **{self.total_resources:,} resources** across **{len([rt for rt, count in self.resource_counts.items() if count > 0])} resource types**, we recommend the **{recommended_approach}** approach for your migration to GCP.

## Migration Approach Analysis

| Approach | Score | Data Completeness | Risk Level | Complexity | Best For |
|----------|-------|-------------------|------------|------------|----------|
"""
        
        for approach in self.migration_approaches:
            score = approach_scores.get(approach.name, 0)
            report_content += f"| {approach.name} | {score}/100 | {approach.data_completeness} | {approach.risk_level} | {approach.complexity} | {', '.join(approach.best_for[:2])}... |\n"
        
        # Find recommended approach details
        recommended_details = next(a for a in self.migration_approaches if a.name == recommended_approach)
        
        report_content += f"""
## Recommended Approach: {recommended_approach}

**Description**: {recommended_details.description}

**Estimated Duration**: {recommended_details.estimated_duration}

### Advantages
"""
        for pro in recommended_details.pros:
            report_content += f"- {pro}\n"
        
        report_content += "\n### Considerations\n"
        for con in recommended_details.cons:
            report_content += f"- {con}\n"
        
        report_content += f"""
## Batch Size Recommendations

| Resource Type | Recommended Batch Size | Estimated Batches | Est. Duration |
|---------------|----------------------|-------------------|---------------|
"""
        
        for resource_type, config in self.batch_recommendations.items():
            if self.resource_counts[resource_type] > 0:
                report_content += f"| {resource_type} | {config['batch_size']} | {config['estimated_batches']} | {config['estimated_duration_hours']:.1f}h |\n"
        
        report_content += f"""
## High-Volume Resource Handling

The following resource types require special handling due to high volume:

"""
        
        for resource_type, strategy in self.high_volume_strategies.items():
            report_content += f"""### {resource_type} ({strategy['count']:,} resources)

**Estimated Duration**: {strategy['estimated_duration']:.1f} hours

**Strategies**:
"""
            for s in strategy['strategies']:
                report_content += f"- {s}\n"
            report_content += "\n"
        
        report_content += """
## Implementation Recommendations

1. **Pre-Migration Testing**: Test the migration process with a subset of data
2. **Monitoring Setup**: Implement comprehensive monitoring for progress and errors
3. **Rollback Planning**: Prepare detailed rollback procedures
4. **Team Coordination**: Assign clear roles and responsibilities
5. **Communication Plan**: Keep stakeholders informed of progress

## Next Steps

1. ✅ Review and approve migration strategy
2. 🔧 Implement recommended tooling and infrastructure
3. 🧪 Conduct pilot migration with sample data
4. 📋 Proceed to Phase 2.2: Resource Migration Prioritization
5. ⚠️ Complete Phase 2.3: Risk Assessment

"""
        
        with open("migration_strategy.md", "w") as f:
            f.write(report_content)
        
        print("[INFO] ✅ Generated migration_strategy.md")

    def generate_resource_sequence_report(self, optimized_sequence):
        """Generate resource migration sequence report"""
        print("[INFO] 📝 Generating resource migration sequence report...")
        
        report_content = f"""# Resource Migration Sequence Plan

**Generated**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  
**Phase**: 2.2 - Resource Migration Prioritization  
**Total Migration Groups**: {len(optimized_sequence)}

## Executive Summary

This document outlines the detailed sequence for migrating **{self.total_resources:,} resources** across **{len(optimized_sequence)} migration groups**. The sequence is optimized for dependency management, parallel processing opportunities, and risk mitigation.

## Migration Group Overview

| Group | Priority | Resources | Total Count | Est. Duration | Parallel |
|-------|----------|-----------|-------------|---------------|----------|
"""
        
        for group in optimized_sequence:
            resource_types = [r['resource_type'] for r in group['resources']]
            report_content += f"| {group['group_name']} | {group['priority']} | {len(resource_types)} types | {group['total_resources']:,} | {group['estimated_duration']} | {'✅' if group['parallel_processing'] else '❌'} |\n"
        
        report_content += """
## Detailed Migration Sequence

"""
        
        total_estimated_hours = 0
        
        for i, group in enumerate(optimized_sequence, 1):
            report_content += f"""### Phase {i}: {group['group_name']}

**Priority**: {group['priority']}  
**Dependencies**: {', '.join(group['dependencies']) if group['dependencies'] else 'None'}  
**Parallel Processing**: {'Enabled' if group['parallel_processing'] else 'Disabled'}  
**Batch Size**: {group['batch_size']}

#### Resources in this group:

| Resource Type | Count | Estimated Batches | Est. Duration |
|---------------|-------|-------------------|---------------|
"""
            
            group_hours = 0
            for resource in group['resources']:
                report_content += f"| {resource['resource_type']} | {resource['count']:,} | {resource['estimated_batches']} | {resource['estimated_hours']:.1f}h |\n"
                group_hours += resource['estimated_hours']
            
            if group['parallel_processing']:
                # For parallel processing, use the maximum time rather than sum
                max_parallel_time = max(r['estimated_hours'] for r in group['resources']) if group['resources'] else 0
                actual_duration = max_parallel_time * 1.2  # Add 20% overhead for coordination
                report_content += f"\n**Actual Duration** (parallel processing): {actual_duration:.1f} hours\n"
                total_estimated_hours += actual_duration
            else:
                report_content += f"\n**Total Duration** (sequential): {group_hours:.1f} hours\n"
                total_estimated_hours += group_hours
            
            if group['dependencies']:
                report_content += f"\n**Prerequisites**: {', '.join(group['dependencies'])} must be completed\n"
            
            report_content += "\n"
        
        report_content += f"""
## Timeline Summary

**Total Estimated Duration**: {total_estimated_hours:.1f} hours ({total_estimated_hours/24:.1f} days)

### Critical Path

The following groups are on the critical path and cannot be parallelized:

"""
        
        critical_path_groups = [g for g in optimized_sequence if not g['parallel_processing'] or g['priority'] <= 3]
        for group in critical_path_groups:
            report_content += f"- **{group['group_name']}** (Priority {group['priority']})\n"
        
        report_content += """
## Reference Resolution Strategy

### Dependency Management

1. **Foundation First**: Organizations, Practitioners, and Locations migrate first
2. **Patient Context**: Patient demographics before clinical data
3. **Clinical Sequence**: Encounters before observations and procedures
4. **Documents Last**: DocumentReference and Media after clinical context

### Reference Validation

- Validate references after each migration group
- Implement reference fixing for broken links
- Monitor reference integrity continuously

## Parallel Processing Plan

### Groups Suitable for Parallel Processing:

"""
        
        parallel_groups = [g for g in optimized_sequence if g['parallel_processing']]
        for group in parallel_groups:
            report_content += f"""#### {group['group_name']}

- **Resource Types**: {len(group['resources'])}
- **Parallel Streams**: Recommended 2-4 concurrent threads
- **Coordination**: Shared progress tracking and error handling

"""
        
        report_content += """
## Quality Assurance Checkpoints

After each migration group:

1. **Resource Count Validation**: Verify all resources migrated
2. **Reference Integrity Check**: Validate all references resolve
3. **Sample Data Verification**: Deep check of representative resources
4. **Performance Validation**: Ensure system responsiveness maintained

## Rollback Procedures

### Group-Level Rollback

If a migration group fails:

1. Stop current migration
2. Delete partially migrated resources from GCP
3. Restart from beginning of failed group
4. Investigate and fix root cause

### Critical Failure Rollback

For critical system failures:

1. Immediate halt of all migration activities
2. Switch users back to Azure system
3. Assess data integrity on both systems
4. Plan recovery strategy

## Next Steps

1. ✅ Review and approve migration sequence
2. 🔧 Implement migration tooling for each group
3. 🧪 Test sequence with sample data
4. 📋 Proceed to Phase 2.3: Risk Assessment
5. 🚀 Begin Phase 3: Infrastructure & Tooling

"""
        
        with open("resource_migration_sequence.md", "w") as f:
            f.write(report_content)
        
        print("[INFO] ✅ Generated resource_migration_sequence.md")

    def generate_risk_assessment_report(self):
        """Generate comprehensive risk assessment report"""
        print("[INFO] 📝 Generating risk assessment report...")
        
        report_content = f"""# Risk Assessment & Mitigation Plan

**Generated**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  
**Phase**: 2.3 - Risk Assessment & Mitigation  
**Overall Risk Level**: {self.risk_profile['overall_risk_level']}

## Executive Summary

This risk assessment identifies **{self.risk_profile['total_risks']} potential risks** for the Azure to GCP FHIR migration, including **{self.risk_profile['high_risks']} high-risk** and **{self.risk_profile['medium_risks']} medium-risk** scenarios. The overall risk level is assessed as **{self.risk_profile['overall_risk_level']}** with an average risk score of **{self.risk_profile['average_risk_score']:.1f}/9**.

## Risk Profile Overview

| Risk Level | Count | Percentage |
|------------|-------|------------|
| High (6-9) | {self.risk_profile['high_risks']} | {(self.risk_profile['high_risks']/self.risk_profile['total_risks']*100):.0f}% |
| Medium (3-5) | {self.risk_profile['medium_risks']} | {(self.risk_profile['medium_risks']/self.risk_profile['total_risks']*100):.0f}% |
| Low (1-2) | {self.risk_profile['low_risks']} | {(self.risk_profile['low_risks']/self.risk_profile['total_risks']*100):.0f}% |

## Risk Register

"""
        
        # Sort risks by score (highest first)
        sorted_risks = sorted(self.risks, key=lambda r: r.risk_score, reverse=True)
        
        for risk in sorted_risks:
            risk_level_icon = "🔴" if risk.risk_score >= 6 else "🟡" if risk.risk_score >= 3 else "🟢"
            
            report_content += f"""### {risk_level_icon} {risk.id}: {risk.title}

**Category**: {risk.category}  
**Probability**: {risk.probability}  
**Impact**: {risk.impact}  
**Risk Score**: {risk.risk_score}/9  
**Owner**: {risk.owner}

**Description**: {risk.description}

#### Mitigation Strategies
"""
            for strategy in risk.mitigation_strategies:
                report_content += f"- {strategy}\n"
            
            report_content += "\n#### Contingency Plans\n"
            for plan in risk.contingency_plans:
                report_content += f"- {plan}\n"
            
            report_content += f"\n**Monitoring Approach**: {risk.monitoring_approach}\n\n---\n\n"
        
        report_content += """
## Risk Mitigation Timeline

### Pre-Migration (Phase 3)
- Implement comprehensive backup procedures
- Set up monitoring and alerting systems
- Conduct authentication testing
- Perform data volume validation

### During Migration (Phase 4-6)
- Continuous monitoring of all risk indicators
- Real-time backup and validation
- Performance and rate limit monitoring
- Reference integrity checking

### Post-Migration (Phase 8-9)
- Extended monitoring period
- Performance validation
- Compliance verification
- User acceptance testing

## Monitoring & Alerting Strategy

### Real-Time Monitoring

1. **Data Integrity Alerts**
   - Resource count discrepancies
   - Reference validation failures
   - Data corruption detection

2. **Performance Alerts**
   - API rate limit warnings
   - Migration progress delays
   - System performance degradation

3. **Security Alerts**
   - Authentication failures
   - Unauthorized access attempts
   - Compliance violations

### Escalation Procedures

| Alert Level | Response Time | Escalation Path |
|-------------|---------------|-----------------|
| Critical | Immediate | Migration Lead → CTO → Executive Team |
| High | 15 minutes | Migration Lead → Project Manager |
| Medium | 1 hour | Technical Team → Migration Lead |
| Low | 4 hours | Log for review |

## Rollback Procedures

### Trigger Conditions

Rollback should be initiated if:

- Critical data loss detected (>1% of patient records)
- System unavailable for >4 hours
- Compliance violations identified
- Data corruption affecting clinical decisions
- Authentication/authorization failure lasting >1 hour

### Rollback Steps

1. **Immediate Actions (0-15 minutes)**
   - Stop all migration activities
   - Switch traffic back to Azure
   - Notify all stakeholders
   - Preserve current GCP state

2. **Assessment Phase (15-60 minutes)**
   - Assess extent of issues
   - Determine data integrity status
   - Evaluate recovery options
   - Document incident details

3. **Recovery Phase (1-4 hours)**
   - Implement chosen recovery strategy
   - Validate system functionality
   - Restore normal operations
   - Begin root cause analysis

## Contingency Planning

### Alternative Migration Strategies

If primary migration approach fails:

1. **Fallback to Patient-Centric Approach**
   - Migrate critical patients first
   - Validate each patient record
   - Gradual rollout strategy

2. **Extended Timeline Approach**
   - Reduce batch sizes
   - Increase validation checkpoints
   - Allow additional time for troubleshooting

3. **Hybrid Cloud Operation**
   - Maintain both systems temporarily
   - Gradual data migration
   - User-by-user transition

### Emergency Contacts

| Role | Primary Contact | Backup Contact |
|------|----------------|----------------|
| Migration Lead | [Name] | [Name] |
| Technical Lead | [Name] | [Name] |
| Compliance Officer | [Name] | [Name] |
| Operations Manager | [Name] | [Name] |

## Success Criteria & KPIs

### Migration Success Criteria

- [ ] 100% of critical clinical data migrated
- [ ] <0.1% data loss acceptable for non-critical resources
- [ ] 99%+ reference integrity maintained
- [ ] System available within 4 hours of completion
- [ ] All compliance requirements met

### Key Performance Indicators

1. **Data Integrity**: Resource counts match ±0.1%
2. **Performance**: Query response time <2 seconds
3. **Availability**: System uptime >99.9%
4. **User Satisfaction**: >95% positive feedback
5. **Compliance**: Zero violations identified

## Risk Review Schedule

- **Daily**: During active migration phases
- **Weekly**: During planning and preparation phases
- **Monthly**: Post-migration monitoring phase

Each review should assess:
- Current risk levels
- New risks identified
- Mitigation effectiveness
- Required plan updates

## Next Steps

1. ✅ Review and approve risk assessment
2. 🔧 Implement monitoring and alerting systems
3. 📋 Assign risk owners and responsibilities
4. 🧪 Test rollback procedures
5. 🚀 Proceed to Phase 3: Infrastructure & Tooling

---

**Document Version**: 1.0  
**Last Updated**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  
**Next Review**: {(datetime.now() + timedelta(days=7)).strftime('%Y-%m-%d')}
"""
        
        with open("risk_assessment.md", "w") as f:
            f.write(report_content)
        
        print("[INFO] ✅ Generated risk_assessment.md")

    def generate_machine_readable_plan(self, recommended_approach, optimized_sequence, approach_scores):
        """Generate machine-readable migration plan"""
        print("[INFO] 🤖 Generating machine-readable migration plan...")
        
        plan = {
            "migration_plan": {
                "generated_date": datetime.now().isoformat(),
                "phase": "2 - Migration Strategy & Planning",
                "recommended_approach": recommended_approach,
                "approach_scores": approach_scores,
                "total_resources": self.total_resources,
                "total_resource_types": len([rt for rt, count in self.resource_counts.items() if count > 0]),
                "estimated_total_duration_hours": sum(
                    max(r['estimated_hours'] for r in group['resources']) * 1.2 
                    if group['parallel_processing'] and group['resources']
                    else sum(r['estimated_hours'] for r in group['resources'])
                    for group in optimized_sequence
                ),
                "migration_groups": optimized_sequence,
                "batch_recommendations": self.batch_recommendations,
                "high_volume_strategies": self.high_volume_strategies,
                "risk_profile": self.risk_profile,
                "risks": [
                    {
                        "id": risk.id,
                        "title": risk.title,
                        "category": risk.category,
                        "probability": risk.probability,
                        "impact": risk.impact,
                        "risk_score": risk.risk_score,
                        "owner": risk.owner
                    } for risk in self.risks
                ]
            }
        }
        
        with open("migration_plan.json", "w") as f:
            json.dump(plan, f, indent=2)
        
        print("[INFO] ✅ Generated migration_plan.json")

    # =============================================================================
    # Main Planning Process
    # =============================================================================
    def run_planning(self):
        """Run complete migration strategy and planning process"""
        print("🚀 Starting Migration Strategy & Planning (Phase 2)")
        print("=" * 60)
        
        if not self.resource_counts:
            print("[ERROR] No resource count data found. Please run Phase 1 discovery first.")
            return
        
        try:
            # Authentication for testing
            self.get_azure_token()
            
            # Task 2.1: Migration Approach Selection
            print("\n🎯 PHASE 2.1: Migration Approach Selection")
            recommended_approach, approach_scores = self.evaluate_migration_approaches()
            
            # Task 2.2: Resource Migration Prioritization
            print("\n📋 PHASE 2.2: Resource Migration Prioritization")
            optimized_sequence = self.create_resource_migration_sequence()
            
            # Task 2.3: Risk Assessment & Mitigation
            print("\n⚠️ PHASE 2.3: Risk Assessment & Mitigation")
            risks = self.conduct_risk_assessment()
            
            # Generate all reports
            print("\n📝 GENERATING REPORTS")
            self.generate_migration_strategy_report(recommended_approach, approach_scores)
            self.generate_resource_sequence_report(optimized_sequence)
            self.generate_risk_assessment_report()
            self.generate_machine_readable_plan(recommended_approach, optimized_sequence, approach_scores)
            
            # Final summary
            total_duration = sum(
                max(r['estimated_hours'] for r in group['resources']) * 1.2
                if group['parallel_processing'] and group['resources']
                else sum(r['estimated_hours'] for r in group['resources'])
                for group in optimized_sequence
            )
            
            print(f"""
🎉 MIGRATION STRATEGY & PLANNING COMPLETE!
{'='*50}

📊 Strategy Summary:
  - Recommended Approach: {recommended_approach}
  - Migration Groups: {len(optimized_sequence)}
  - Estimated Duration: {total_duration:.1f} hours ({total_duration/24:.1f} days)
  - Risk Level: {self.risk_profile['overall_risk_level']}

📁 Generated Deliverables:
  ✅ migration_strategy.md
  ✅ resource_migration_sequence.md
  ✅ risk_assessment.md
  ✅ migration_plan.json

🚀 Ready for Phase 3: Infrastructure & Tooling!
""")
            
        except Exception as e:
            print(f"[ERROR] Planning failed: {e}")
            raise

def main():
    parser = argparse.ArgumentParser(description="Migration Strategy & Planning Tool - Phase 2")
    parser.add_argument("--config", 
                       default="/home/bhagatsingh/shell_scriptsb/src/common_lib/configfile.ini",
                       help="Path to configuration file")
    
    args = parser.parse_args()
    
    try:
        planner = MigrationStrategyPlanner(args.config)
        planner.run_planning()
        
    except FileNotFoundError:
        print(f"[ERROR] Configuration file not found: {args.config}")
        print("[ERROR] Please ensure config file exists and Phase 1 discovery has been completed.")
    except Exception as e:
        print(f"[ERROR] Planning failed: {e}")
        raise

if __name__ == "__main__":
    main()
