-- Heliostat's headless Hyprland on Arch (Hyprland 0.57.2, which reads its config as Lua only).
-- Installed as ~dev/.config/hypr/hyprland.lua by setup.sh. Based on trial/deploy/hypr-057/hyprland-057.lua.
hl.monitor({ output = "HEADLESS-2", mode = "1920x1080@120", position = "0x0", scale = "1" })
hl.monitor({ output = "", mode = "1920x1080@120", position = "auto", scale = "1" })

-- Runs at the first frame, so only once hyprland-add-headless-output has made the output (as exec-once did).
hl.on("hyprland.start", function()
    hl.exec_cmd("dbus-update-activation-environment --systemd WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE XDG_CURRENT_DESKTOP")
    hl.exec_cmd([[foot --font=monospace:size=28 sh -c 'while :; do printf "\r%s  " "$(date +%H:%M:%S.%N | cut -c1-12)"; sleep 0.016; done']])
end)

hl.config({
    misc = {
        disable_hyprland_logo = true,
        disable_splash_rendering = true,
        -- systemd restarts Hyprland here, so the start-hyprland wrapper is not used; without this it says so on screen
        disable_watchdog_warning = true,
    },
    animations = { enabled = false },
    ecosystem = { no_update_news = true, no_donation_nag = true },
    debug = { disable_logs = false },
})
