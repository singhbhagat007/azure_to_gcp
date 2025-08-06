#!/bin/bash

set -euo pipefail

# FHIR Bulk Export Script - Organization Resources Only
# Usage:
#   ./script.sh              # Start new export (default)
#   ./script.sh full         # Start new export
#   ./script.sh resume       # Resume checking previous export
#   ./script.sh check        # Quick status check of previous export
#   ./script.sh download-only # Download from completed export

TOKEN_FILE="token.txt"
FHIR_BASE_URL="https://akos-staging.azurehealthcareapis.com"
EXPORT_ENDPOINT="${FHIR_BASE_URL}/\$export?_type=Organization"
HEADERS_FILE="headers.tmp"
STATUS_FILE="status_response.json"
EXPORT_DIR="/home/bhagatsingh/home1_bigdata/fhir_exports"
MAX_RETRIES=60   # 10 minutes should be enough for Organization only
SLEEP_INTERVAL=10

log() {
  echo -e "\033[1;34m[INFO]\033[0m $1"
}

error() {
  echo -e "\033[1;31m[ERROR]\033[0m $1"
}

refresh_token() {
  log "🔒 Bearer token expired. Refreshing via az CLI..."
  BEARER_TOKEN=$(az account get-access-token --resource "$FHIR_BASE_URL" --query accessToken -o tsv 2>/dev/null || true)
  if [[ -z "$BEARER_TOKEN" ]]; then
    error "Failed to refresh token. Run: az login"
    exit 1
  fi
  echo "$BEARER_TOKEN" > "$TOKEN_FILE"
  log "✅ Token refreshed."
}

validate_token() {
  log "Validating bearer token..."
  HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -X GET "$FHIR_BASE_URL/Patient?_count=1" \
    -H "Authorization: Bearer $BEARER_TOKEN" -H "Accept: application/fhir+json")

  if [[ "$HTTP_CODE" -ne 200 ]]; then
    error "Token invalid or expired (HTTP $HTTP_CODE)."
    refresh_token
    BEARER_TOKEN=$(<"$TOKEN_FILE")
  else
    log "✅ Bearer token is valid."
  fi
}

download_resource() {
  local URL="$1"
  local FILENAME="$2.ndjson"
  local TMP_FILE=$(mktemp)

  HTTP_CODE=$(curl -s -L --write-out "%{http_code}" --output "$TMP_FILE" "$URL")

  if [[ "$HTTP_CODE" -ne 200 ]]; then
    error "Failed to download $FILENAME (HTTP $HTTP_CODE)"
    rm -f "$TMP_FILE"
    return 1
  fi

  mv "$TMP_FILE" "$EXPORT_DIR/$FILENAME"
  log "✅ Downloaded $FILENAME"
  return 0
}

download_outputs() {
  # Check if status file exists and has valid output
  if [[ ! -f "$STATUS_FILE" ]]; then
    error "Status file $STATUS_FILE not found. Cannot download outputs."
    return 1
  fi

  # Check if the status file contains output data
  if ! jq -e '.output' "$STATUS_FILE" >/dev/null 2>&1; then
    error "No output data found in status file. Export may not have completed successfully."
    return 1
  fi

  # Check if output array is empty
  local output_count=$(jq '.output | length' "$STATUS_FILE" 2>/dev/null || echo "0")
  if [[ "$output_count" -eq 0 ]]; then
    log "⚠️ No resources available for download."
    return 0
  fi

  log "📥 Checking available resources..."
  jq -r '.output[].type' "$STATUS_FILE" | sort | uniq | sed 's/^/[INFO] 📌 Found resource type: /'

  mkdir -p "$EXPORT_DIR"

  local failures=0
  jq -c '.output[]' "$STATUS_FILE" | while read -r entry; do
    TYPE=$(echo "$entry" | jq -r '.type')
    URL=$(echo "$entry" | jq -r '.url')

    if [[ "$URL" == "null" || -z "$URL" ]]; then
      log "⚠️ Skipping $TYPE — no valid URL"
      continue
    fi

    log "⬇️ Downloading $TYPE..."
    if ! download_resource "$URL" "$TYPE"; then
      ((failures++))
    fi
  done

  log "✅ All available downloads attempted."
  if [[ "$failures" -gt 0 ]]; then
    error "$failures resources failed to download."
    return 1
  fi
  return 0
}

check_export_status() {
  local content_location="$1"
  local retries="$2"
  
  HTTP_CODE=$(curl -s -w "%{http_code}" -o "$STATUS_FILE" -X GET "$content_location" \
    -H "Authorization: Bearer $BEARER_TOKEN" \
    -H "Accept: application/fhir+json")

  # Show more detailed progress information
  local elapsed_time=$((retries * SLEEP_INTERVAL))
  local minutes=$((elapsed_time / 60))
  local seconds=$((elapsed_time % 60))
  
  case "$HTTP_CODE" in
    "202")
      # Check if we can get any progress information from the response
      if [[ -f "$STATUS_FILE" ]] && jq -e '.progress' "$STATUS_FILE" >/dev/null 2>&1; then
        local progress=$(jq -r '.progress // "unknown"' "$STATUS_FILE")
        log "⏳ [$retries/$MAX_RETRIES] Export processing... Progress: $progress (${minutes}m ${seconds}s elapsed)"
      else
        log "⏳ [$retries/$MAX_RETRIES] Export processing... (${minutes}m ${seconds}s elapsed)"
      fi
      return 202
      ;;
    "200")
      if jq -e '.output' "$STATUS_FILE" >/dev/null 2>&1; then
        log "✅ Export completed after ${minutes}m ${seconds}s!"
        return 200
      else
        error "200 OK received but no 'output' found in response."
        if [[ -f "$STATUS_FILE" ]]; then
          log "Response content:"
          cat "$STATUS_FILE"
        fi
        return 1
      fi
      ;;
    "401")
      log "🔒 Token expired, refreshing..."
      return 401
      ;;
    *)
      error "Unexpected HTTP status: $HTTP_CODE after ${minutes}m ${seconds}s"
      if [[ -f "$STATUS_FILE" ]]; then
        log "Response content:"
        cat "$STATUS_FILE"
      fi
      return 1
      ;;
  esac
}

run_export() {
  log "🚀 Triggering bulk export for Organization resources only..."
  
  # Initial export request
  RESPONSE_CODE=$(curl -s -D "$HEADERS_FILE" -w "%{http_code}" -o /dev/null -X GET "$EXPORT_ENDPOINT" \
    -H "Authorization: Bearer $BEARER_TOKEN" \
    -H "Accept: application/fhir+json" \
    -H "Prefer: respond-async")

  if [[ "$RESPONSE_CODE" -ne 202 ]]; then
    error "Export request failed with HTTP $RESPONSE_CODE"
    if [[ -f "$HEADERS_FILE" ]]; then
      cat "$HEADERS_FILE"
    fi
    exit 1
  fi

  CONTENT_LOCATION=$(grep -i "Content-Location:" "$HEADERS_FILE" | awk '{print $2}' | tr -d '\r')
  if [[ -z "$CONTENT_LOCATION" ]]; then
    error "Export failed. No Content-Location returned."
    log "Response headers:"
    cat "$HEADERS_FILE"
    exit 1
  fi
  
  log "📡 Export started. Polling: $CONTENT_LOCATION"
  log "⏰ Maximum wait time: $((MAX_RETRIES * SLEEP_INTERVAL / 60)) minutes"

  # Save the content location for potential resume
  echo "$CONTENT_LOCATION" > "content_location.txt"
  
  for ((i=1; i<=MAX_RETRIES; i++)); do
    sleep "$SLEEP_INTERVAL"
    
    case $(check_export_status "$CONTENT_LOCATION" "$i") in
      200)
        return 0  # Success
        ;;
      202)
        continue  # Still processing
        ;;
      401)
        refresh_token
        BEARER_TOKEN=$(<"$TOKEN_FILE")
        ;;
      *)
        exit 1  # Error
        ;;
    esac
  done

  # Timeout reached
  error "Export did not complete in $((MAX_RETRIES * SLEEP_INTERVAL / 60)) minutes."
  error ""
  error "🔍 Troubleshooting suggestions:"
  error "  1. Organization export is usually fast - if timing out, check server status"
  error "  2. Run with 'download-only' mode later: ./script.sh download-only"
  error "  3. Check server status: curl -I '$FHIR_BASE_URL/metadata'"
  error "  4. For other resources, modify EXPORT_ENDPOINT in script"
  error "     Example: \$export?_type=Patient,Observation"
  error ""
  error "💾 Content location saved to 'content_location.txt' for manual checking"
  exit 1
}

# MAIN
MODE="${1:-full}"

# Show help if requested
case "$MODE" in
  "help"|"-h"|"--help")
    show_help
    exit 0
    ;;
esac

if ! command -v jq >/dev/null; then
  error "'jq' is required but not installed."
  exit 1
fi

if [[ ! -f "$TOKEN_FILE" ]]; then
  error "token.txt not found. Run: az account get-access-token --resource $FHIR_BASE_URL -o tsv > token.txt"
  exit 1
fi

BEARER_TOKEN=$(<"$TOKEN_FILE")
validate_token

log "📋 Configured to export: Organization resources only"
log "🔗 Export endpoint: $EXPORT_ENDPOINT"
log "📁 Download directory: $EXPORT_DIR"

show_help() {
  echo "FHIR Bulk Export Script - Organization Resources Only"
  echo "===================================================="
  echo ""
  echo "Usage: $0 [mode]"
  echo ""
  echo "This script exports only Organization resources from the FHIR server."
  echo ""
  echo "Modes:"
  echo "  full         Start new export and download (default)"
  echo "  resume       Resume checking a previous export"
  echo "  check        Quick status check of previous export"
  echo "  download-only Download from completed export"
  echo "  help         Show this help message"
  echo ""
  echo "Examples:"
  echo "  $0                    # Export Organization resources"
  echo "  $0 check              # Check if Organization export is done"
  echo "  $0 resume             # Resume waiting for Organization export"
  echo "  $0 download-only      # Download Organization.ndjson file"
  echo ""
  echo "Files created:"
  echo "  token.txt                                  Bearer token (create with: az account get-access-token)"
  echo "  content_location.txt                       Export polling URL (auto-created)"
  echo "  status_response.json                       Export status response (auto-created)"
  echo "  /home/bhagatsingh/home1_bigdata/fhir_exports/  Downloaded Organization.ndjson file"
}

case "$MODE" in
  "download-only")
    if [[ ! -f "$STATUS_FILE" ]]; then
      error "Cannot run in download-only mode: $STATUS_FILE not found."
      exit 1
    fi
    log "🔄 Running in download-only mode..."
    ;;
  "check")
    if [[ ! -f "content_location.txt" ]]; then
      error "Cannot check status: content_location.txt not found."
      exit 1
    fi
    CONTENT_LOCATION=$(<"content_location.txt")
    log "🔍 Checking export status: $CONTENT_LOCATION"
    
    HTTP_CODE=$(curl -s -w "%{http_code}" -o "$STATUS_FILE" -X GET "$CONTENT_LOCATION" \
      -H "Authorization: Bearer $BEARER_TOKEN" \
      -H "Accept: application/fhir+json")
    
    case "$HTTP_CODE" in
      "202")
        log "⏳ Export still processing..."
        exit 0
        ;;
      "200")
        if jq -e '.output' "$STATUS_FILE" >/dev/null 2>&1; then
          log "✅ Export completed! Ready for download."
          local count=$(jq '.output | length' "$STATUS_FILE")
          log "📊 Found $count resource files to download."
          exit 0
        else
          error "Export returned 200 but no output found."
          exit 1
        fi
        ;;
      *)
        error "Export status check failed with HTTP $HTTP_CODE"
        exit 1
        ;;
    esac
    ;;
  "resume")
    if [[ ! -f "content_location.txt" ]]; then
      error "Cannot resume: content_location.txt not found."
      error "This file is created when an export is started."
      exit 1
    fi
    CONTENT_LOCATION=$(<"content_location.txt")
    log "🔄 Resuming export check from: $CONTENT_LOCATION"
    
    # Check current status
    for ((i=1; i<=MAX_RETRIES; i++)); do
      case $(check_export_status "$CONTENT_LOCATION" "$i") in
        200)
          break  # Success, continue to download
          ;;
        202)
          sleep "$SLEEP_INTERVAL"
          continue  # Still processing
          ;;
        401)
          refresh_token
          BEARER_TOKEN=$(<"$TOKEN_FILE")
          ;;
        *)
          exit 1  # Error
          ;;
      esac
    done
    ;;
  "full"|*)
    run_export
    ;;
esac

if download_outputs; then
  log "🎉 Export process completed successfully!"
else
  error "Export process completed but download failed."
  exit 1
fi
