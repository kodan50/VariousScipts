#!/bin/bash
# lanscan.sh - simple LAN scanner for macOS (works on stock Catalina bash 3.2)
#
# usage: ./lanscan.sh 192.168.1 [oui-file]
#
# Pings the /24 to populate the ARP cache, then lists each device with its
# MAC address, vendor (from the IEEE OUI list) and hostname.
#
# Vendor lookup needs the IEEE oui.txt in the same directory as this script
# (or pass its path as the second argument):
#   https://standards-oui.ieee.org/oui/oui.txt
#
# Hostname lookup tries, in order: reverse DNS, macOS system resolver
# (includes mDNS/Bonjour), then NetBIOS.

net=${1:-192.168.1}
dir=$(cd "$(dirname "$0")" && pwd)
oui_file=${2:-$dir/oui.txt}

if [ ! -r "$oui_file" ]; then
  echo "OUI file not found: $oui_file (vendor column will show unknown)" >&2
fi

# Build an "AABBCC VENDOR NAME" table from the IEEE oui.txt format.
# Lines look like: 00-00-0C   (hex)    CISCO SYSTEMS, INC.
oui_table=$(mktemp)
trap 'rm -f "$oui_table"' EXIT
if [ -r "$oui_file" ]; then
  awk '/\(hex\)/ {
         gsub(/\r/, "")
         p = toupper($1); gsub(/-/, "", p)
         sub(/^.*\(hex\)[ \t]*/, "")
         print p " " $0
       }' "$oui_file" > "$oui_table"
fi

# Prints "name|source", or nothing if every method fails.
get_hostname() {
  local ip=$1 name

  # 1. Reverse DNS
  name=$(host -W 1 "$ip" 2>/dev/null | awk '/pointer/ {print $NF}')
  if [ -n "$name" ]; then echo "${name%.}|dns"; return; fi

  # 2. System resolver (includes mDNS/Bonjour)
  name=$(dscacheutil -q host -a ip_address "$ip" 2>/dev/null | awk '/^name:/ {print $2; exit}')
  if [ -n "$name" ]; then echo "$name|system"; return; fi

  # 3. NetBIOS (Windows, NAS, some printers)
  name=$(smbutil status -ae "$ip" 2>/dev/null | awk -F': ' '/^Server:/ {print $2; exit}')
  if [ -n "$name" ]; then echo "$name|netbios"; return; fi
}

# Ping sweep in parallel to populate the ARP cache
for i in $(seq 1 254); do
  ping -c1 -t1 "$net.$i" >/dev/null 2>&1 &
done
wait

printf "%-16s %-18s %-28s %s\n" IP MAC VENDOR HOSTNAME

total=0
named=0
unnamed_list=""

while read -r ip mac; do
  prefix=$(echo "$mac" | tr -d ':' | cut -c1-6)
  vendor=$(grep -m1 "^$prefix " "$oui_table" | cut -d' ' -f2-)

  # Second hex digit of first byte 2, 6, A or E = locally administered
  # (randomized/private MAC), so no vendor match is expected.
  if [ -z "$vendor" ]; then
    case "$(echo "$mac" | cut -c2)" in
      2|6|A|E) vendor="(randomized MAC)" ;;
      *)       vendor="(unknown)" ;;
    esac
  fi

  result=$(get_hostname "$ip")
  total=$((total + 1))
  if [ -n "$result" ]; then
    named=$((named + 1))
    hostcol="${result%|*}  [${result#*|}]"
  else
    hostcol="** NO HOSTNAME **"
    unnamed_list="$unnamed_list$ip ($mac)"$'\n'
  fi

  printf "%-16s %-18s %-28.28s %s\n" "$ip" "$mac" "$vendor" "$hostcol"
done < <(
  # macOS arp drops leading zeros in each octet (a4:83:e7:1:2:3), so pad them
  arp -an | grep -v incomplete | awk '
    {
      ip = $2; gsub(/[()]/, "", ip)
      mac = $4
      if (mac == "ff:ff:ff:ff:ff:ff" || ip ~ /^(224|239)\./) next
      n = split(mac, o, ":")
      out = ""
      for (i = 1; i <= n; i++) {
        if (length(o[i]) == 1) o[i] = "0" o[i]
        out = out (i > 1 ? ":" : "") toupper(o[i])
      }
      print ip, out
    }' | sort -t. -k4 -n
)

echo
echo "Devices found: $total   With hostname: $named   Without: $((total - named))"
if [ -n "$unnamed_list" ]; then
  echo "No hostname:"
  printf "%s" "$unnamed_list" | sed 's/^/  /'
fi
