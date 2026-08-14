#!/usr/bin/env bash
# Place the Olist Brazilian E-Commerce Public Dataset where the pipeline expects it.
#
# This script does NOT download anything on its own initiative. The dataset is
# ~120 MB behind a Kaggle account and its licence (CC BY-NC-SA 4.0) is
# non-commercial, so pulling it automatically on someone's machine is not a
# decision this repository gets to make. It verifies, it does not acquire.
#
# The whole platform runs without the real dataset:
#     make demo          # everything, over the committed fixtures
#
# Usage:
#     ./scripts/fetch_olist.sh                       # check what is present
#     ./scripts/fetch_olist.sh --kaggle              # download via the Kaggle CLI
#     ./scripts/fetch_olist.sh --from ~/Downloads    # copy from an existing folder

set -euo pipefail

TARGET_DIR="${COMMERCE_RAW_DIR:-data/raw/olist}"
KAGGLE_DATASET="olistbr/brazilian-ecommerce"

EXPECTED_FILES=(
  "olist_customers_dataset.csv"
  "olist_geolocation_dataset.csv"
  "olist_order_items_dataset.csv"
  "olist_order_payments_dataset.csv"
  "olist_order_reviews_dataset.csv"
  "olist_orders_dataset.csv"
  "olist_products_dataset.csv"
  "olist_sellers_dataset.csv"
  "product_category_name_translation.csv"
)

usage() {
  sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
}

report_status() {
  local missing=0
  echo "Checking ${TARGET_DIR}"
  for file in "${EXPECTED_FILES[@]}"; do
    if [[ -f "${TARGET_DIR}/${file}" ]]; then
      printf '  present  %s\n' "${file}"
    else
      printf '  MISSING  %s\n' "${file}"
      missing=$((missing + 1))
    fi
  done

  if [[ ${missing} -eq 0 ]]; then
    echo
    echo "All ${#EXPECTED_FILES[@]} source files present. Next:"
    echo "    uv run commerce data validate --source ${TARGET_DIR}"
    echo "    uv run commerce warehouse load --source ${TARGET_DIR}"
    echo "    uv run commerce analytics build && uv run commerce analytics test"
    return 0
  fi

  echo
  echo "${missing} file(s) missing. Obtain the dataset from:"
  echo "    https://www.kaggle.com/datasets/${KAGGLE_DATASET}"
  echo "Unzip it into ${TARGET_DIR}, or re-run with --kaggle or --from <dir>."
  echo
  echo "The repository is fully runnable without it: make demo"
  return 1
}

download_with_kaggle() {
  if ! command -v kaggle >/dev/null 2>&1; then
    echo "The Kaggle CLI is not installed. See https://github.com/Kaggle/kaggle-api" >&2
    exit 1
  fi
  echo "Downloading ${KAGGLE_DATASET} (~45 MB compressed) into ${TARGET_DIR}"
  mkdir -p "${TARGET_DIR}"
  kaggle datasets download -d "${KAGGLE_DATASET}" -p "${TARGET_DIR}" --unzip
}

copy_from() {
  local source_dir="$1"
  [[ -d "${source_dir}" ]] || { echo "No such directory: ${source_dir}" >&2; exit 1; }
  mkdir -p "${TARGET_DIR}"
  for file in "${EXPECTED_FILES[@]}"; do
    if [[ -f "${source_dir}/${file}" ]]; then
      cp "${source_dir}/${file}" "${TARGET_DIR}/"
      printf '  copied  %s\n' "${file}"
    fi
  done
}

case "${1:-}" in
  -h|--help) usage ;;
  --kaggle)  download_with_kaggle ;;
  --from)    copy_from "${2:?--from requires a directory}" ;;
  "")        ;;
  *)         echo "Unknown option: $1" >&2; exit 1 ;;
esac

report_status
