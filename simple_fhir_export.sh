#!/bin/bash

set -euo pipefail

# Simple FHIR Organization Export - All in One
# Usage: 
#   ./script.sh                    # Auto mode
#   ./script.sh manual-sas         # Use manually generated SAS URLs from sas_urls.txt

MODE="${1:-auto}"

TOKEN_FILE="token.txt"
FHIR_BASE_URL="https://akos-staging.azurehealthcareapis.com"
EXPORT_DIR="/home/bhagatsingh/home1_bigdata/fhir_exports"
MAX_RETRIES=120  # 20 minutes max
SLEEP_INTERVAL=10

log() {
  echo -e "\033[1;34m[INFO]\033[0m $1"
}

error() {
  echo -e "\033[1;31m[ERROR]\033[0m $1"
}

success() {
  echo -e "\033[1;32m[SUCCESS]\033[0m $1"
}

# Instructions for manual SAS mode
show_manual_sas_help() {
  echo ""
  echo "🔧 MANUAL SAS MODE INSTRUCTIONS:"
  echo "================================"
  echo ""
  echo "1. First, run in auto mode to get the blob URLs:"
  echo "   ./script.sh"
  echo ""
  echo "2. When download fails, copy the blob URLs from the error message"
  echo ""
  echo "3. For each blob URL, go to Azure Portal:"
  echo "   - Navigate to Storage Account > Containers > [export-container]"
  echo "   - Find the Organization-*.ndjson file"
  echo "   - Go to 'Shared access tokens' tab"
  echo "   - Set permissions to 'Read', expiry to +1 hour"
  echo "   - Click 'Generate SAS token and URL'"
  echo "   - Copy the 'Blob SAS URL'"
  echo ""
  echo "4. Create a file called 'sas_urls.txt' with the SAS URLs (one per line):"
  echo "   echo 'https://akosmdstorage.blob.core.windows.net/export-123/Organization-456.ndjson?sp=r&st=...' > sas_urls.txt"
  echo ""
  echo "5. Run in manual SAS mode:"
  echo "   ./script.sh manual-sas"
  echo ""
}

# Download using manual SAS URLs
download_with_manual_sas() {
  local sas_file="sas_urls.txt"
  
  if [[ ! -f "$sas_file" ]]; then
    error "SAS URLs file not found: $sas_file"
    show_manual_sas_help
    exit 1
  fi
  
  log "📥 Downloading using manual SAS URLs from $sas_file"
  mkdir -p "$EXPORT_DIR"
  
  local success_count=0
  local total_count=0
  
  while IFS= read -r sas_url; do
    # Skip empty lines and comments
    [[ -z "$sas_url" || "$sas_url" =~ ^[[:space:]]*# ]] && continue
    
    ((total_count++))
    log "⬇️ Downloading from SAS URL #$total_count..."
    log "🔗 URL: ${sas_url:0:100}..." # Show first 100 chars
    
    local temp_file=$(mktemp)
    local HTTP_CODE=$(curl -s -L --write-out "%{http_code}" --output "$temp_file" "$sas_url")
    
    if [[ "$HTTP_CODE" == "200" ]]; then
      # Extract filename from URL or use generic name
      local filename=$(basename "$sas_url" | cut -d'?' -f1)
      [[ -z "$filename" || "$filename" == "." ]] && filename="Organization-${total_count}.ndjson"
      
      mv "$temp_file" "$EXPORT_DIR/$filename"
      ((success_count++))
      success "Downloaded $filename"
    else
      error "Failed to download file #$total_count (HTTP $HTTP_CODE)"
      log "🔍 Response preview:"
      head -n 5 "$temp_file" 2>/dev/null || echo "No response body"
      rm -f "$temp_file"
    fi
  done < "$sas_file"
  
  if [[ "$success_count" -gt 0 ]]; then
    success "✅ Downloaded $success_count/$total_count files successfully!"
    return 0
  else
    error "❌ No files downloaded successfully"
    return 1
  fi
}

# Clean up any old files
cleanup_old_files() {
  rm -f content_location.txt status_response.json headers.tmp 2>/dev/null || true
}

# Refresh token if needed
refresh_token() {
  log "🔒 Refreshing bearer token..."
  BEARER_TOKEN=$(az account get-access-token --resource "$FHIR_BASE_URL" --query accessToken -o tsv 2>/dev/null || true)
  if [[ -z "$BEARER_TOKEN" ]]; then
    error "Failed to refresh token. Run: az login"
    exit 1
  fi
  echo "$BEARER_TOKEN" > "$TOKEN_FILE"
  log "✅ Token refreshed"
}

# Validate token
validate_token() {
  local HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -X GET "$FHIR_BASE_URL/Patient?_count=1" \
    -H "Authorization: Bearer $BEARER_TOKEN" -H "Accept: application/fhir+json")

  if [[ "$HTTP_CODE" -ne 200 ]]; then
    refresh_token
    BEARER_TOKEN=$(<"$TOKEN_FILE")
  fi
}

# Start export and get polling URL
start_export() {
  log "🚀 Starting Organization export..."
  
  # Try different export configurations to get proper SAS URLs
  # These configurations should tell Azure FHIR to generate SAS tokens
  local export_configs=(
    # Config 1: Standard export with SAS request header
    "${FHIR_BASE_URL}/\$export?_type=Organization|X-MS-UseAccessToken: false"
    # Config 2: Export with container specification  
    "${FHIR_BASE_URL}/\$export?_type=Organization&_container=https://akosmdstorage.blob.core.windows.net/|X-MS-UseAccessToken: false"
    # Config 3: Export with explicit SAS request
    "${FHIR_BASE_URL}/\$export?_type=Organization&_format=ndjson|X-MS-Generate-SAS: true"
    # Config 4: Standard export (fallback)
    "${FHIR_BASE_URL}/\$export?_type=Organization|"
  )
  
  local RESPONSE_CODE
  local config_tried=0
  
  for config in "${export_configs[@]}"; do
    ((config_tried++))
    local endpoint=$(echo "$config" | cut -d'|' -f1)
    local extra_header=$(echo "$config" | cut -d'|' -f2)
    
    log "🔄 Trying export config $config_tried/4:"
    log "   📡 Endpoint: $endpoint"
    log "   🔧 Header: $extra_header"
    
    local curl_headers=("-H" "Authorization: Bearer $BEARER_TOKEN" 
                       "-H" "Accept: application/fhir+json" 
                       "-H" "Prefer: respond-async")
    
    # Add extra header if specified
    if [[ -n "$extra_header" ]]; then
      curl_headers+=("-H" "$extra_header")
    fi
    
    RESPONSE_CODE=$(curl -s -D "headers.tmp" -w "%{http_code}" -o /dev/null -X GET "$endpoint" "${curl_headers[@]}")

    if [[ "$RESPONSE_CODE" == "202" ]]; then
      CONTENT_LOCATION=$(grep -i "Content-Location:" "headers.tmp" | awk '{print $2}' | tr -d '\r')
      if [[ -n "$CONTENT_LOCATION" ]]; then
        log "✅ Export started successfully with config $config_tried"
        log "📡 Export started, polling: $CONTENT_LOCATION"
        echo "$CONTENT_LOCATION" > "content_location.txt"
        return 0
      fi
    else
      log "⚠️ Config $config_tried failed with HTTP $RESPONSE_CODE"
      if [[ -f "headers.tmp" ]]; then
        log "   Response headers:"
        head -n 5 "headers.tmp" 2>/dev/null || true
      fi
    fi
  done
  
  error "All export configurations failed"
  error "This suggests the Azure FHIR service may need additional configuration"
  error "to generate SAS tokens for blob downloads."
  if [[ -f "headers.tmp" ]]; then
    log "Last response headers:"
    cat "headers.tmp"
  fi
  exit 1
}

# Wait for export to complete
wait_for_completion() {
  local CONTENT_LOCATION=$(<"content_location.txt")
  log "⏳ Waiting for export to complete (max 20 minutes)..."
  
  for ((i=1; i<=MAX_RETRIES; i++)); do
    local elapsed_time=$((i * SLEEP_INTERVAL))
    local minutes=$((elapsed_time / 60))
    local seconds=$((elapsed_time % 60))
    
    sleep "$SLEEP_INTERVAL"
    
    local HTTP_CODE=$(curl -s -w "%{http_code}" -o "status_response.json" -X GET "$CONTENT_LOCATION" \
      -H "Authorization: Bearer $BEARER_TOKEN" \
      -H "Accept: application/fhir+json")

    case "$HTTP_CODE" in
      "200")
        if jq -e '.output' "status_response.json" >/dev/null 2>&1; then
          success "Export completed after ${minutes}m ${seconds}s!"
          return 0
        else
          error "Export returned 200 but no output found"
          return 1
        fi
        ;;
      "202")
        log "⏳ [$i/$MAX_RETRIES] Still processing... (${minutes}m ${seconds}s elapsed)"
        ;;
      "401")
        log "🔒 Token expired, refreshing..."
        refresh_token
        BEARER_TOKEN=$(<"$TOKEN_FILE")
        ;;
      *)
        error "Export failed with HTTP $HTTP_CODE"
        cat "status_response.json" 2>/dev/null || true
        return 1
        ;;
    esac
  done
  
  error "Export timed out after 20 minutes"
  return 1
}

# Generate SAS token for blob URL using Azure CLI (fallback method)
generate_sas_url() {
  local blob_url="$1"
  
  # Extract storage account, container, and blob name from URL
  local storage_account=$(echo "$blob_url" | sed -n 's|https://\([^.]*\)\.blob\.core\.windows\.net.*|\1|p')
  local container=$(echo "$blob_url" | sed -n 's|.*/\([^/]*\)/[^/]*$|\1|p')
  local blob_name=$(basename "$blob_url")
  
  log "🔧 Generating SAS token for blob using Azure CLI..."
  log "   📦 Storage Account: $storage_account"
  log "   📁 Container: $container"  
  log "   📄 Blob: $blob_name"
  
  # Generate SAS token (valid for 1 hour)
  local expiry=$(date -d '+1 hour' -u +%Y-%m-%dT%H:%M:%SZ)
  local sas_token=$(az storage blob generate-sas \
    --account-name "$storage_account" \
    --container-name "$container" \
    --name "$blob_name" \
    --permissions r \
    --expiry "$expiry" \
    --output tsv 2>/dev/null)
  
  if [[ -n "$sas_token" ]]; then
    local sas_url="${blob_url}?${sas_token}"
    log "✅ Generated SAS URL successfully"
    echo "$sas_url"
    return 0
  else
    error "Failed to generate SAS token using Azure CLI"
    return 1
  fi
}

# Download the organization file
download_files() {
  log "📥 Downloading Organization data..."
  
  # Create directory
  mkdir -p "$EXPORT_DIR"
  
  # Debug: Show the status response content
  log "🔍 DEBUG: Export status response:"
  cat "status_response.json" | jq '.' 2>/dev/null || cat "status_response.json"
  
  # Check if access token is required for downloads
  local requires_token=$(jq -r '.requiresAccessToken // false' "status_response.json" 2>/dev/null)
  log "🔍 DEBUG: requiresAccessToken = $requires_token"
  
  # Get download URLs from status response
  local download_urls=$(jq -r '.output[].url' "status_response.json" 2>/dev/null)
  
  if [[ -z "$download_urls" ]]; then
    error "No download URLs found in export response"
    log "🔍 DEBUG: Full status response:"
    cat "status_response.json" 2>/dev/null || echo "Status file not readable"
    return 1
  fi
  
  log "🔍 DEBUG: Found download URLs:"
  echo "$download_urls"
  
  local success_count=0
  local total_count=0
  
  while IFS= read -r url; do
    ((total_count++))
    if [[ "$url" != "null" && -n "$url" ]]; then
      log "⬇️ Downloading Organization file from: $url"
      local temp_file=$(mktemp)
      local error_file=$(mktemp)
      
      # Determine download strategy based on requiresAccessToken
      local download_success=false
      local max_download_retries=12
      local download_retry_interval=10
      
      for ((retry=1; retry<=max_download_retries; retry++)); do
        log "🔍 DEBUG: Download attempt $retry/$max_download_retries"
        
        local HTTP_CODE
        if [[ "$requires_token" == "true" ]]; then
          log "🔐 Using Bearer token (requiresAccessToken=true)"
          HTTP_CODE=$(curl -s -L --write-out "%{http_code}" --output "$temp_file" --stderr "$error_file" "$url" \
            -H "Authorization: Bearer $BEARER_TOKEN")
        else
          log "🔓 No Bearer token (requiresAccessToken=false, expecting SAS token in URL)"
          HTTP_CODE=$(curl -s -L --write-out "%{http_code}" --output "$temp_file" --stderr "$error_file" "$url")
        fi
        
        log "🔍 DEBUG: Download HTTP response code: $HTTP_CODE"
        
        if [[ "$HTTP_CODE" == "200" ]]; then
          mv "$temp_file" "$EXPORT_DIR/Organization.ndjson"
          ((success_count++))
          success "Downloaded Organization.ndjson"
          download_success=true
          break
        elif [[ "$HTTP_CODE" == "404" ]]; then
          log "⏳ Blob not ready yet, waiting ${download_retry_interval}s... (attempt $retry/$max_download_retries)"
          if [[ $retry -lt $max_download_retries ]]; then
            sleep $download_retry_interval
            continue
          fi
        elif [[ "$HTTP_CODE" == "403" ]] && [[ "$requires_token" == "false" ]]; then
          log "🔍 DEBUG: Got 403 with requiresAccessToken=false - trying with Bearer token anyway"
          local HTTP_CODE_RETRY=$(curl -s -L --write-out "%{http_code}" --output "$temp_file" "$url" \
            -H "Authorization: Bearer $BEARER_TOKEN")
          
          if [[ "$HTTP_CODE_RETRY" == "200" ]]; then
            mv "$temp_file" "$EXPORT_DIR/Organization.ndjson"
            ((success_count++))
            success "Downloaded Organization.ndjson (Bearer token worked despite requiresAccessToken=false)"
            download_success=true
            break
          else
            log "🔍 DEBUG: Bearer token also failed with HTTP $HTTP_CODE_RETRY"
            
            # Last resort: try generating SAS URL with Azure CLI
            log "🔧 Attempting SAS token generation as fallback..."
            local sas_url=$(generate_sas_url "$url")
            if [[ -n "$sas_url" ]]; then
              local HTTP_CODE_SAS=$(curl -s -L --write-out "%{http_code}" --output "$temp_file" "$sas_url")
              if [[ "$HTTP_CODE_SAS" == "200" ]]; then
                mv "$temp_file" "$EXPORT_DIR/Organization.ndjson"
                ((success_count++))
                success "Downloaded Organization.ndjson (using generated SAS token)"
                download_success=true
                break
              else
                log "🔍 DEBUG: SAS token attempt failed with HTTP $HTTP_CODE_SAS"
              fi
            fi
          fi
        fi
        
        # Show error details on final attempt
        if [[ $retry -eq $max_download_retries ]]; then
          error "Failed to download file after $max_download_retries attempts (final HTTP $HTTP_CODE)"
          log "🔍 DEBUG: Final error response body:"
          head -n 20 "$temp_file" 2>/dev/null || echo "No response body"
          log "🔍 DEBUG: Checking URL format..."
          if [[ "$url" == *"?sv="* || "$url" == *"&sv="* ]]; then
            log "✅ URL appears to have SAS token embedded"
          else
            log "❌ URL does not appear to have SAS token"
            log "💡 FHIR server configuration issue: requiresAccessToken=$requires_token but URL has no SAS token"
            log "💡 This suggests the FHIR server needs configuration to generate proper download URLs"
            log ""
            log "🔧 MANUAL WORKAROUND AVAILABLE:"
            log "   1. Extract blob name from URL: $(basename "$url")"
            log "   2. Generate SAS token with Azure CLI:"
            log "      az storage blob generate-sas --account-name akosmdstorage \\"
            log "        --container-name $(echo "$url" | sed -n 's|.*/\([^/]*\)/[^/]*$|\1|p') \\"
            log "        --name $(basename "$url") --permissions r --expiry $(date -d '+1 hour' -u +%Y-%m-%dT%H:%M:%SZ)"
            log "   3. Or download manually from Azure Portal"
          fi
        fi
      done
      
      rm -f "$temp_file" "$error_file"
      
      if [[ "$download_success" == "false" ]]; then
        error "❌ Download failed after all retry attempts"
      fi
    fi
  done <<< "$download_urls"
  
  if [[ "$success_count" -gt 0 ]]; then
    return 0
  else
    error "🔍 DEBUG: No files successfully downloaded (attempted: $total_count, succeeded: $success_count)"
    return 1
  fi
}

# Show final results
show_results() {
  log "📊 Export Summary:"
  
  # Find all downloaded files
  local downloaded_files=$(find "$EXPORT_DIR" -name "*.ndjson" 2>/dev/null || true)
  
  if [[ -n "$downloaded_files" ]]; then
    success "✅ Organization export completed successfully!"
    echo "$downloaded_files" | while IFS= read -r file; do
      if [[ -f "$file" ]]; then
        local file_size=$(du -h "$file" | cut -f1)
        local record_count=$(wc -l < "$file" 2>/dev/null || echo "unknown")
        local filename=$(basename "$file")
        
        log "📁 File: $file"
        log "📏 Size: $file_size"
        log "🔢 Records: $record_count organizations"
        log ""
      fi
    done
  else
    error "❌ Export failed - no files downloaded"
    exit 1
  fi
}

# Cleanup function
cleanup() {
  rm -f headers.tmp content_location.txt status_response.json 2>/dev/null || true
}

# Main execution
# Main execution
main() {
  case "$MODE" in
    "help"|"-h"|"--help")
      echo "🏥 FHIR Organization Export Script"
      echo "=================================="
      echo ""
      echo "Usage:"
      echo "  $0                 # Auto mode - full export process"
      echo "  $0 manual-sas      # Manual SAS mode - use pre-generated SAS URLs"
      echo "  $0 help            # Show this help"
      echo ""
      echo "Auto Mode:"
      echo "  - Automatically starts FHIR export"
      echo "  - Waits for completion"
      echo "  - Attempts automatic download with SAS token generation"
      echo ""
      echo "Manual SAS Mode:"
      echo "  - Use when auto mode fails due to SAS token issues"
      echo "  - Requires manually generated SAS URLs in 'sas_urls.txt'"
      show_manual_sas_help
      exit 0
      ;;
    "manual-sas")
      log "🔧 MANUAL SAS MODE: Using pre-generated SAS URLs"
      log "📁 Destination: $EXPORT_DIR"
      
      if download_with_manual_sas; then
        show_results
        success "🎉 Manual SAS download completed!"
      else
        error "💥 Manual SAS download failed."
        exit 1
      fi
      ;;
    "auto"|*)
      log "🏥 FHIR Organization Export Starting..."
      log "🎯 Target: Organization resources only"
      log "📁 Destination: $EXPORT_DIR"
      log "🔐 Trying multiple configurations to request SAS token generation from Azure FHIR"
      
      # Check prerequisites
      if ! command -v jq >/dev/null; then
        error "jq is required but not installed"
        exit 1
      fi
      
      if [[ ! -f "$TOKEN_FILE" ]]; then
        error "token.txt not found. Run: az account get-access-token --resource $FHIR_BASE_URL -o tsv > token.txt"
        exit 1
      fi
      
      # Clean up old files
      cleanup_old_files
      
      # Load and validate token
      BEARER_TOKEN=$(<"$TOKEN_FILE")
      validate_token
      
      # Execute the export process
      if start_export && wait_for_completion && download_files; then
        show_results
        cleanup
        success "🎉 All done! Your Organization data is ready."
      else
        cleanup
        error "💥 Export failed. Check the logs above for details."
        echo ""
        log "💡 TIP: If download failed due to SAS token issues, try manual mode:"
        log "   1. Copy the blob URLs from the error messages above"
        log "   2. Generate SAS tokens manually in Azure Portal"
        log "   3. Run: $0 manual-sas"
        show_manual_sas_help
        exit 1
      fi
      ;;
  esac
}

# Run main function
main "$@"
