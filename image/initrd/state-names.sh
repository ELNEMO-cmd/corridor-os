# shellcheck shell=sh
# Called before switch_root, with the verified image as the overlay lower layer.
read_state_name() (
    export LC_ALL=C
    kind=$1
    file=$2
    [ -f "$file" ] && [ ! -L "$file" ] || exit 1
    value=$(head -c 65 "$file" | tr -cd 'a-z0-9_-') || exit 1
    # Check the original bytes because shell substitution strips trailing LF and
    # may drop NUL. Accept a single value with zero or one final LF.
    if ! printf '%s\n' "$value" | cmp -s "$file" - &&
       ! printf '%s' "$value" | cmp -s "$file" -; then
        exit 1
    fi
    case "$kind" in
        hostname)
            [ "${#value}" -le 63 ] || exit 1
            case "$value" in ''|-*|*-|*[!a-z0-9-]*) exit 1 ;; esac
            ;;
        username)
            [ "${#value}" -le 32 ] || exit 1
            case "$value" in [a-z]*) ;; *) exit 1 ;; esac
            case "$value" in *[!a-z0-9_-]*|root|nobody) exit 1 ;; esac
            ;;
        *) exit 1 ;;
    esac
    printf '%s\n' "$value"
)

kiosk_name_available() (
    root=$1
    name=$2
    [ ! -e "$root/home/$name" ] && [ ! -L "$root/home/$name" ] || exit 1
    awk -F: -v name="$name" '$1 == name { found=1 } END { exit found }' \
        "$root/etc/passwd" "$root/etc/group" || exit 1
    for file in "$root"/usr/lib/sysusers.d/*.conf "$root"/usr/local/lib/sysusers.d/*.conf \
                "$root"/etc/sysusers.d/*.conf; do
        [ -f "$file" ] || continue
        awk -v name="$name" '
            $1 ~ /^(u!?|g|m)$/ && ($2 == name || $2 == "\"" name "\"") { found=1 }
            END { exit found }
        ' "$file" || exit 1
    done
)

install_state_names() (
    root=$1
    runtime=$2
    state=$3
    hostname=corridor
    username=corridor
    if [ -d "$state" ] && [ ! -L "$state" ]; then
        if [ -e "$state/hostname" ] || [ -L "$state/hostname" ]; then
            hostname=$(read_state_name hostname "$state/hostname") || {
                hostname=corridor
                say "corridor-state: invalid hostname, using corridor"
            }
        fi
        if [ -e "$state/username" ] || [ -L "$state/username" ]; then
            if ! username=$(read_state_name username "$state/username") ||
               { [ "$username" != corridor ] && ! kiosk_name_available "$root" "$username"; }; then
                username=corridor
                say "corridor-state: invalid or reserved username, using corridor"
            fi
        fi
    fi

    printf '%s\n' "$hostname" > "$root/etc/hostname" || exit 1
    printf '%s\n' "$username" > "$runtime/username" || exit 1
    [ "$username" != corridor ] || exit 0

    # Keep a stable primary group for kiosk devices. Override the packaged home
    # declaration so tmpfiles creates the selected user's private home.
    mkdir -p "$root/etc/sysusers.d" "$root/etc/tmpfiles.d" || exit 1
    printf 'g corridor -\nu %s -:corridor "Corridor kiosk" /home/%s /bin/bash\n' \
        "$username" "$username" > "$root/etc/sysusers.d/corridor.conf" || exit 1
    printf 'd /home/%s 0700 %s corridor -\n' "$username" "$username" \
        > "$root/etc/tmpfiles.d/corridor.conf" || exit 1
    for service in corridor-sway corridor-eco-session; do
        dropin=$root/etc/systemd/system/$service.service.d
        mkdir -p "$dropin" || exit 1
        printf '[Service]\nUser=%s\n' "$username" > "$dropin/10-username.conf" || exit 1
    done
)

# A crypt(5) hash (yescrypt or SHA-512 only) on a single line, zero or one final LF.
read_password_hash() (
    file=$1
    [ -f "$file" ] && [ ! -L "$file" ] || exit 1
    value=$(head -c 200 "$file" | LC_ALL=C tr -cd '$./A-Za-z0-9=') || exit 1
    if ! printf '%s\n' "$value" | cmp -s "$file" - &&
       ! printf '%s' "$value" | cmp -s "$file" -; then
        exit 1
    fi
    # shellcheck disable=SC2016 # literal $ in the crypt(5) pattern
    printf '%s\n' "$value" | LC_ALL=C grep -Eqx \
        '\$y\$[./A-Za-z0-9]+\$[./A-Za-z0-9]{1,86}\$[./A-Za-z0-9]{43}|\$6\$(rounds=[1-9][0-9]{3,8}\$)?[./A-Za-z0-9]{1,16}\$[./A-Za-z0-9]{86}' ||
        exit 1
    printf '%s\n' "$value"
)

# With a valid state/ssh-password-hash, corridor-ssh-password.service sets it for the
# kiosk user and sshd allows password logins for it. Root stays key-only either way.
install_ssh_password() (
    root=$1
    state=$2
    file=$state/ssh-password-hash
    [ -d "$state" ] && [ ! -L "$state" ] || exit 0
    [ -e "$file" ] || [ -L "$file" ] || exit 0
    if ! hash=$(read_password_hash "$file"); then
        say "corridor-state: invalid ssh-password-hash, SSH stays key-only"
        exit 0
    fi
    (umask 077 && mkdir -p "$root/etc/corridor" &&
        printf '%s\n' "$hash" > "$root/etc/corridor/ssh-password-hash") || exit 1
    mkdir -p "$root/etc/ssh/sshd_config.d" &&
        printf 'PasswordAuthentication yes\nPermitRootLogin prohibit-password\n' \
            > "$root/etc/ssh/sshd_config.d/10-corridor-password.conf"
)

# Restore the sshd host keys saved under state/ssh-host-keys, so an image update keeps the
# laptop's SSH identity. Only complete, regular-file key pairs are used; a missing or
# damaged type is left for sshd-keygen to create (corridor-ssh-hostkeys.service saves it).
install_ssh_host_keys() (
    root=$1
    state=$2
    dir=$state/ssh-host-keys
    [ -d "$dir" ] && [ ! -L "$dir" ] || exit 0
    for type in rsa ecdsa ed25519; do
        key=$dir/ssh_host_${type}_key
        pub=$key.pub
        [ -f "$key" ] && [ ! -L "$key" ] && [ -s "$key" ] || continue
        [ -f "$pub" ] && [ ! -L "$pub" ] && [ -s "$pub" ] || continue
        [ "$(head -n 1 "$key")" = '-----BEGIN OPENSSH PRIVATE KEY-----' ] || continue
        mkdir -p "$root/etc/ssh" || exit 1
        install -m 0600 -o 0 -g 0 "$key" "$root/etc/ssh/ssh_host_${type}_key" &&
            install -m 0644 -o 0 -g 0 "$pub" "$root/etc/ssh/ssh_host_${type}_key.pub" || exit 1
    done
)
