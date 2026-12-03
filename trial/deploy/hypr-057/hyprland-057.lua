-- Headless Hyprland 0.57.2 on a render node only (patched aquamarine, AQ_HEADLESS_RENDER_NODE).
-- The live desktop's config on container 480 (~/.config/hypr/hyprland-057.lua). 0.57 reads its config as Lua only;
-- 0.55.2 keeps hyprland-rn.conf.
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
