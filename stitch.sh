#!/bin/bash

if [ "$#" -eq 0 ]; then
    echo "Usage: ./stitch.sh scene*.mp4 [-s speed_percentage]"
    echo "Example: ./stitch.sh scene*.mp4 -s 10"
    exit 1
fi

SPEED_PERCENT=0
FILES=()

# Parse arguments to separate the -s flag from the video files
while [[ $# -gt 0 ]]; do
    case $1 in
        -s|--speed)
            SPEED_PERCENT="$2"
            shift 2
            ;;
        *)
            FILES+=("$1")
            shift
            ;;
    esac
done

if [ ${#FILES[@]} -eq 0 ]; then
    echo "Error: No video files provided."
    exit 1
fi

# Sort the files numerically (so scene10 comes after scene9, not scene1)
IFS=$'\n' FILES=($(printf "%s\n" "${FILES[@]}" | awk '{ match($0, /[0-9]+/); print substr($0, RSTART, RLENGTH) "\t" $0 }' | sort -n | cut -f2-))
unset IFS

# Convert percentage to a decimal factor (e.g., 10 -> 1.10)
FACTOR=$(awk "BEGIN {print 1 + ($SPEED_PERCENT / 100)}")

LIST_FILE="concat_list.txt"
> "$LIST_FILE"

for f in "${FILES[@]}"; do
    if [ -f "$f" ]; then
        echo "file '$PWD/$f'" >> "$LIST_FILE"
    else
        echo "Warning: File '$f' not found, skipping."
    fi
done

if [ ! -s "$LIST_FILE" ]; then
    echo "Error: No valid input files found."
    rm -f "$LIST_FILE"
    exit 1
fi

echo "Stitching ${#FILES[@]} files in numerical order with a ${SPEED_PERCENT}% speed increase (Factor: ${FACTOR}x) -> final.mov..."

ffmpeg -y -f concat -safe 0 -i "$LIST_FILE" \
-filter_complex "[0:v]setpts=PTS/${FACTOR}[v];[0:a]atempo=${FACTOR}[a]" \
-map "[v]" -map "[a]" \
-c:v libx264 -pix_fmt yuv420p -tag:v avc1 \
-c:a aac -b:a 192k \
final.mov

if [ $? -eq 0 ]; then
    echo "SUCCESS! Created final.mov"
else
    echo "Error during FFmpeg processing."
fi

rm -f "$LIST_FILE"
