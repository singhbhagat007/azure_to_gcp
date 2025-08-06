import requests
import configparser

# === 1. Read config values ===
config = configparser.ConfigParser()
config.read("/home/bhagatsingh/shell_scriptsb/src/common_lib/configfile.ini")

tenant_id = config.get("azure", "tenant_id")
client_id = config.get("azure", "client_id")
client_secret = config.get("azure", "client_secret")
fhir_base_url = config.get("azure", "fhir_base_url")  # e.g. https://akos.azurehealthcareapis.com

# === 2. Generate Bearer token ===
token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
payload = {
    "grant_type": "client_credentials",
    "client_id": client_id,
    "client_secret": client_secret,
    "scope": f"{fhir_base_url}/.default"
}
headers = {"Content-Type": "application/x-www-form-urlencoded"}

print("[INFO] Requesting access token...")
token_resp = requests.post(token_url, data=payload, headers=headers)
token_resp.raise_for_status()
access_token = token_resp.json()["access_token"]
print("[INFO] Access token acquired.")

# === 3. Fetch 10 Patient records ===
fhir_url = f"{fhir_base_url}/Patient?_count=10"
fhir_headers = {
    "Authorization": f"Bearer {access_token}",
    "Accept": "application/fhir+json"
}

print(f"[INFO] Fetching 10 patients from {fhir_base_url} ...")
patient_resp = requests.get(fhir_url, headers=fhir_headers)
patient_resp.raise_for_status()
bundle = patient_resp.json()

print("[INFO] Received FHIR Bundle with", len(bundle.get("entry", [])), "entries.")

# === 4. Output or save ===
import json
with open("patients_bundle.json", "w") as f:
    json.dump(bundle, f, indent=2)

print("[INFO] Saved patient bundle to patients_bundle.json")

