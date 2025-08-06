import requests
import json
from datetime import datetime, timedelta

def get_fhir_bearer_token(use_production=False):
    """
    Get bearer token for Azure FHIR API using client credentials flow
    
    Args:
        use_production (bool): If True, uses production scope, otherwise staging
    """
    
    # Your Azure AD credentials
    client_id = "29f2ea03-2629-43b6-902c-0848615fda14"
    client_secret = "6WG8Q~cKpWk2lns02Yn_B_ysyzVyE~uj43loKdmW"
    tenant_id = "10265c15-f5be-409f-915c-0304f218d37e"
    
    # Token endpoint and scope
    token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
    
    # Choose scope based on environment
    if use_production:
        scope = "https://akos.azurehealthcareapis.com/.default"
        environment = "PRODUCTION"
    else:
        scope = "https://akos-staging.azurehealthcareapis.com/.default"
        environment = "STAGING"
    
    print(f"🌍 Environment: {environment}")
    print(f"🎯 Scope: {scope}")
    
    # Request headers
    headers = {
        'Content-Type': 'application/x-www-form-urlencoded'
    }
    
    # Request body for client credentials grant
    data = {
        'grant_type': 'client_credentials',
        'client_id': client_id,
        'client_secret': client_secret,
        'scope': scope
    }
    
    try:
        # Make the token request
        print("Requesting bearer token...")
        response = requests.post(token_url, headers=headers, data=data)
        
        # Check if request was successful
        if response.status_code == 200:
            token_data = response.json()
            
            access_token = token_data['access_token']
            expires_in = token_data['expires_in']  # seconds
            token_type = token_data['token_type']
            
            # Calculate expiration time
            expiration_time = datetime.now() + timedelta(seconds=expires_in)
            
            print("✅ Token retrieved successfully!")
            print(f"Token Type: {token_type}")
            print(f"Expires in: {expires_in} seconds ({expires_in/3600:.1f} hours)")
            print(f"Expires at: {expiration_time.strftime('%Y-%m-%d %H:%M:%S')}")
            print(f"\n🔑 Bearer Token:")
            print(f"{access_token}")
            
            return {
                'access_token': access_token,
                'token_type': token_type,
                'expires_in': expires_in,
                'expires_at': expiration_time
            }
            
        else:
            print(f"❌ Token request failed!")
            print(f"Status Code: {response.status_code}")
            print(f"Response: {response.text}")
            return None
            
    except requests.exceptions.RequestException as e:
        print(f"❌ Request error: {e}")
        return None
    except Exception as e:
        print(f"❌ Unexpected error: {e}")
        return None


def test_fhir_api_with_token(bearer_token, use_production=False):
    """
    Test the FHIR API with the bearer token
    
    Args:
        bearer_token (str): The access token
        use_production (bool): If True, uses production URL, otherwise staging
    """
    if use_production:
        fhir_base_url = "https://akos.azurehealthcareapis.com"
    else:
        fhir_base_url = "https://akos-staging.azurehealthcareapis.com"
    
    headers = {
        'Authorization': f'Bearer {bearer_token}',
        'Accept': 'application/fhir+json'
    }
    
    try:
        # Test with a simple metadata request
        print("\n🧪 Testing FHIR API connectivity...")
        response = requests.get(f"{fhir_base_url}/metadata", headers=headers)
        
        if response.status_code == 200:
            print("✅ FHIR API connection successful!")
            print(f"Response status: {response.status_code}")
            return True
        else:
            print(f"❌ FHIR API test failed!")
            print(f"Status Code: {response.status_code}")
            print(f"Response: {response.text}")
            return False
            
    except Exception as e:
        print(f"❌ FHIR API test error: {e}")
        return False


def get_patient_count(bearer_token, use_production=False):
    """
    Get the count of Patient resources in the FHIR server
    
    Args:
        bearer_token (str): The access token
        use_production (bool): If True, uses production URL, otherwise staging
    """
    if use_production:
        fhir_base_url = "https://akos.azurehealthcareapis.com"
    else:
        fhir_base_url = "https://akos-staging.azurehealthcareapis.com"
    
    headers = {
        'Authorization': f'Bearer {bearer_token}',
        'Accept': 'application/fhir+json'
    }
    
    try:
        print("\n👥 Getting Patient resource count...")
        
        # Use _summary=count to get only the count without actual resources
        response = requests.get(f"{fhir_base_url}/Patient?_summary=count", headers=headers)
        
        if response.status_code == 200:
            data = response.json()
            
            # Extract total count from the Bundle
            total_count = data.get('total', 'Unknown')
            resource_type = data.get('resourceType', 'Unknown')
            
            print(f"✅ Patient count retrieved successfully!")
            print(f"📊 Resource Type: {resource_type}")
            print(f"👥 Total Patients: {total_count}")
            
            # Show additional bundle info if available
            if 'link' in data:
                print(f"🔗 Response has pagination links")
            
            return {
                'total_count': total_count,
                'resource_type': resource_type,
                'full_response': data
            }
            
        else:
            print(f"❌ Patient count request failed!")
            print(f"Status Code: {response.status_code}")
            print(f"Response: {response.text}")
            return None
            
    except Exception as e:
        print(f"❌ Patient count error: {e}")
        return None


# Main execution
if __name__ == "__main__":
    print("=== Azure FHIR Bearer Token Generator ===\n")
    
    # Choose environment (set to True for production)
    USE_PRODUCTION = False  # Change to True to use production scope
    
    print(f"🔧 Configuration:")
    if USE_PRODUCTION:
        print("   Environment: PRODUCTION")
        print("   FHIR URL: https://akos.azurehealthcareapis.com")
        print("   Scope: https://akos.azurehealthcareapis.com/.default")
    else:
        print("   Environment: STAGING")
        print("   FHIR URL: https://akos-staging.azurehealthcareapis.com")
        print("   Scope: https://akos-staging.azurehealthcareapis.com/.default")
    
    print("\n" + "="*60)
    
    # Get the bearer token
    token_info = get_fhir_bearer_token(use_production=USE_PRODUCTION)
    
    if token_info:
        # Test the API with the token
        api_success = test_fhir_api_with_token(token_info['access_token'], use_production=USE_PRODUCTION)
        
        if api_success:
            # Get patient count
            patient_info = get_patient_count(token_info['access_token'], use_production=USE_PRODUCTION)
        
        print(f"\n📋 Bearer Token Summary:")
        print(f"   Token: {token_info['access_token'][:20]}...{token_info['access_token'][-10:]}")
        print(f"   Expires: {token_info['expires_at'].strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"\n🔑 Use this in your API calls:")
        print(f"   Authorization: Bearer {token_info['access_token']}")
    else:
        print("Failed to retrieve bearer token. Please check your credentials.")
