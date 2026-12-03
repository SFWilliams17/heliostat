-- Private headless Hyprland 0.57.2 for testing beside the live desktop (private-start.sh 057): own socket, own D-Bus
-- session and portal. 0.55.2 uses hyprland-private.conf, the same settings in its own config language.
hl.monitor({ output = "HEADLESS-2", mode = "1920x1080@120", position = "0x0", scale = "1" })
hl.monitor({ output = "", mode = "1920x1080@120", position = "auto", scale = "1" })

hl.on("hyprland.start", function()
    hl.exec_cmd([[sh -c 'env | grep -E "^(DBUS_SESSION_BUS_ADDRESS|WAYLAND_DISPLAY|HYPRLAND_INSTANCE_SIGNATURE|HYPR_VERSION)=" > $HOME/hypr057/env']])
    hl.exec_cmd([[sh -c '$XDPH > $HOME/hypr057/xdph.log 2>&1']])
    hl.exec_cmd([[sh -c 'sleep 1; exec /usr/libexec/xdg-desktop-portal > $HOME/hypr057/xdp.log 2>&1']])
    hl.exec_cmd([[foot --font=monospace:size=28 sh -c 'while :; do printf "\r%s  " "$(date +%H:%M:%S.%N | cut -c1-12)"; sleep 0.016; done']])
end)

hl.config({
    misc = { disable_hyprland_logo = true, disable_splash_rendering = true, disable_watchdog_warning = true },
    animations = { enabled = false },
    ecosystem = { no_update_news = true, no_donation_nag = true },
    debug = { disable_logs = false },
})
