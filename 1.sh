curl -X POST "https://login.microsoftonline.com/10265c15-f5be-409f-915c-0304f218d37e/oauth2/v2.0/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=client_credentials" \
  -d "client_id=05bd6de0-2350-414c-8c6b-08b7f91f367e" \
  -d "scope=https://akos.azurehealthcareapis.com/.default"

