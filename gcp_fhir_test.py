#!/usr/bin/env python3
"""
FHIR Store Test Script
Tests connectivity and basic operations with Google Cloud Healthcare FHIR API
"""

import json
import os
import sys
from datetime import datetime
import requests
from google.oauth2 import service_account
from google.auth.transport.requests import Request

class FHIRStoreTester:
    def __init__(self, service_account_path, project_id, location, dataset_id, fhir_store_id):
        self.project_id = project_id
        self.location = location
        self.dataset_id = dataset_id
        self.fhir_store_id = fhir_store_id
        
        # Build FHIR base URL
        self.fhir_base_url = (
            f"https://healthcare.googleapis.com/v1/projects/{project_id}/"
            f"locations/{location}/datasets/{dataset_id}/fhirStores/{fhir_store_id}/fhir"
        )
        
        # Initialize credentials
        self.credentials = self._load_credentials(service_account_path)
        self.access_token = None
        
    def _load_credentials(self, service_account_path):
        """Load service account credentials"""
        try:
            credentials = service_account.Credentials.from_service_account_file(
                service_account_path,
                scopes=['https://www.googleapis.com/auth/cloud-healthcare']
            )
            print(f"✅ Credentials loaded successfully from: {service_account_path}")
            return credentials
        except Exception as e:
            print(f"❌ Failed to load credentials: {e}")
            sys.exit(1)
    
    def _get_access_token(self):
        """Get fresh access token"""
        try:
            if self.credentials.expired or not self.credentials.token:
                self.credentials.refresh(Request())
            self.access_token = self.credentials.token
            print("✅ Access token obtained successfully")
            return True
        except Exception as e:
            print(f"❌ Failed to get access token: {e}")
            return False
    
    def _make_request(self, method, endpoint, data=None):
        """Make authenticated request to FHIR API"""
        if not self.access_token:
            if not self._get_access_token():
                return None, "Failed to get access token"
        
        url = f"{self.fhir_base_url}{endpoint}"
        headers = {
            'Authorization': f'Bearer {self.access_token}',
            'Content-Type': 'application/fhir+json',
            'Accept': 'application/fhir+json'
        }
        
        try:
            if method == 'GET':
                response = requests.get(url, headers=headers, timeout=30)
            elif method == 'POST':
                response = requests.post(url, headers=headers, json=data, timeout=30)
            elif method == 'PUT':
                response = requests.put(url, headers=headers, json=data, timeout=30)
            elif method == 'DELETE':
                response = requests.delete(url, headers=headers, timeout=30)
            
            return response, None
        except requests.exceptions.RequestException as e:
            return None, str(e)
    
    def test_connectivity(self):
        """Test basic connectivity to FHIR store"""
        print("\n🔍 Testing FHIR Store Connectivity...")
        print(f"FHIR Store URL: {self.fhir_base_url}")
        
        response, error = self._make_request('GET', '/metadata')
        
        if error:
            print(f"❌ Connectivity test failed: {error}")
            return False
        
        if response.status_code == 200:
            print("✅ FHIR store is accessible!")
            try:
                metadata = response.json()
                print(f"   FHIR Version: {metadata.get('fhirVersion', 'Unknown')}")
                print(f"   Software: {metadata.get('software', {}).get('name', 'Unknown')}")
                return True
            except:
                print("   (Could not parse metadata)")
                return True
        else:
            print(f"❌ FHIR store returned status {response.status_code}")
            print(f"   Response: {response.text}")
            return False
    
    def test_patient_operations(self):
        """Test basic Patient resource operations"""
        print("\n👤 Testing Patient Operations...")
        
        # Create test patient
        test_patient = {
            "resourceType": "Patient",
            "name": [{
                "given": ["Test"],
                "family": "Patient",
                "text": "Test Patient"
            }],
            "gender": "unknown",
            "birthDate": "1990-01-01",
            "identifier": [{
                "system": "test-system",
                "value": f"test-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            }]
        }
        
        # Test CREATE
        print("  Testing Patient CREATE...")
        response, error = self._make_request('POST', '/Patient', test_patient)
        
        if error or response.status_code not in [200, 201]:
            print(f"❌ Failed to create patient: {error or response.text}")
            return False
        
        created_patient = response.json()
        patient_id = created_patient.get('id')
        print(f"✅ Patient created with ID: {patient_id}")
        
        # Test READ
        print("  Testing Patient READ...")
        response, error = self._make_request('GET', f'/Patient/{patient_id}')
        
        if error or response.status_code != 200:
            print(f"❌ Failed to read patient: {error or response.text}")
            return False
        
        print("✅ Patient read successfully")
        
        # Test UPDATE
        print("  Testing Patient UPDATE...")
        created_patient['name'][0]['given'] = ["Updated", "Test"]
        response, error = self._make_request('PUT', f'/Patient/{patient_id}', created_patient)
        
        if error or response.status_code not in [200, 201]:
            print(f"❌ Failed to update patient: {error or response.text}")
            return False
        
        print("✅ Patient updated successfully")
        
        # Test SEARCH
        print("  Testing Patient SEARCH...")
        response, error = self._make_request('GET', '/Patient?family=Patient&_count=5')
        
        if error or response.status_code != 200:
            print(f"❌ Failed to search patients: {error or response.text}")
            return False
        
        search_results = response.json()
        total = search_results.get('total', 0)
        print(f"✅ Patient search returned {total} results")
        
        # Test DELETE
        print("  Testing Patient DELETE...")
        response, error = self._make_request('DELETE', f'/Patient/{patient_id}')
        
        if error or response.status_code not in [200, 204]:
            print(f"❌ Failed to delete patient: {error or response.text}")
            return False
        
        print("✅ Patient deleted successfully")
        return True
    
    def test_observation_operations(self):
        """Test basic Observation resource operations"""
        print("\n📊 Testing Observation Operations...")
        
        # Create test observation
        test_observation = {
            "resourceType": "Observation",
            "status": "final",
            "category": [{
                "coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                    "code": "vital-signs"
                }]
            }],
            "code": {
                "coding": [{
                    "system": "http://loinc.org",
                    "code": "8310-5",
                    "display": "Body temperature"
                }]
            },
            "valueQuantity": {
                "value": 36.5,
                "unit": "C",
                "system": "http://unitsofmeasure.org",
                "code": "Cel"
            },
            "effectiveDateTime": "2023-01-01T10:00:00Z"
        }
        
        print("  Testing Observation CREATE...")
        response, error = self._make_request('POST', '/Observation', test_observation)
        
        if error or response.status_code not in [200, 201]:
            print(f"❌ Failed to create observation: {error or response.text}")
            return False
        
        created_observation = response.json()
        observation_id = created_observation.get('id')
        print(f"✅ Observation created with ID: {observation_id}")
        
        # Test READ
        print("  Testing Observation READ...")
        response, error = self._make_request('GET', f'/Observation/{observation_id}')
        
        if error or response.status_code != 200:
            print(f"❌ Failed to read observation: {error or response.text}")
            return False
        
        print("✅ Observation read successfully")
        
        # Clean up
        response, error = self._make_request('DELETE', f'/Observation/{observation_id}')
        if response and response.status_code in [200, 204]:
            print("✅ Observation cleanup completed")
        
        return True
    
    def test_bundle_operations(self):
        """Test Bundle operations (transaction)"""
        print("\n📦 Testing Bundle Operations...")
        
        bundle = {
            "resourceType": "Bundle",
            "type": "transaction",
            "entry": [
                {
                    "request": {
                        "method": "POST",
                        "url": "Patient"
                    },
                    "resource": {
                        "resourceType": "Patient",
                        "name": [{
                            "given": ["Bundle"],
                            "family": "Test"
                        }],
                        "gender": "unknown"
                    }
                }
            ]
        }
        
        response, error = self._make_request('POST', '', bundle)
        
        if error or response.status_code not in [200, 201]:
            print(f"❌ Bundle transaction failed: {error or response.text}")
            return False
        
        print("✅ Bundle transaction completed successfully")
        return True
    
    def run_comprehensive_test(self):
        """Run all tests"""
        print("🚀 Starting FHIR Store Comprehensive Test")
        print("=" * 50)
        
        print(f"Project ID: {self.project_id}")
        print(f"Location: {self.location}")
        print(f"Dataset: {self.dataset_id}")
        print(f"FHIR Store: {self.fhir_store_id}")
        
        tests_passed = 0
        total_tests = 4
        
        # Test 1: Connectivity
        if self.test_connectivity():
            tests_passed += 1
        
        # Test 2: Patient operations
        if self.test_patient_operations():
            tests_passed += 1
        
        # Test 3: Observation operations
        if self.test_observation_operations():
            tests_passed += 1
        
        # Test 4: Bundle operations
        if self.test_bundle_operations():
            tests_passed += 1
        
        # Summary
        print("\n" + "=" * 50)
        print(f"📋 Test Summary: {tests_passed}/{total_tests} tests passed")
        
        if tests_passed == total_tests:
            print("🎉 All tests passed! Your FHIR store is working correctly.")
            return True
        else:
            print("⚠️  Some tests failed. Please check the errors above.")
            return False

def main():
    # Configuration
    SERVICE_ACCOUNT_PATH = "/home/bhagatsingh/shell_scriptsb/src/credentials/fhir-key.json"  # Update this path
    PROJECT_ID = "akosmd-datastorage"
    LOCATION = "us-central1"
    DATASET_ID = "Akos_CCA"
    FHIR_STORE_ID = "production"
    
    # Check if service account file exists
    if not os.path.exists(SERVICE_ACCOUNT_PATH):
        print(f"❌ Service account file not found: {SERVICE_ACCOUNT_PATH}")
        print("Please make sure the file path is correct.")
        sys.exit(1)
    
    # Create tester and run tests
    tester = FHIRStoreTester(
        SERVICE_ACCOUNT_PATH,
        PROJECT_ID,
        LOCATION,
        DATASET_ID,
        FHIR_STORE_ID
    )
    
    success = tester.run_comprehensive_test()
    sys.exit(0 if success else 1)

if __name__ == "__main__":
    main()
