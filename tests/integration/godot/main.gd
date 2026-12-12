extends Node2D

var player := Vector2(240, 150)
var target := Vector2.ZERO
var events := []
var build := FileAccess.get_file_as_string("res://build.txt").strip_edges()


func _ready() -> void:
    var save := FileAccess.open("user://save.txt", FileAccess.WRITE)
    save.store_string(build)
    save.close()
    report()


func _input(event: InputEvent) -> void:
    if event is InputEventKey and not event.echo:
        var key := "other"
        if event.keycode == KEY_LEFT:
            key = "left"
        elif event.keycode == KEY_RIGHT:
            key = "right"
        events.append([key, event.pressed, Time.get_unix_time_from_system()])
        if event.pressed:
            player.x += 80 * (int(key == "right") - int(key == "left"))
    elif event is InputEventMouseButton and event.pressed:
        target = event.position
        events.append(["click", event.button_index, target.x])
    else:
        return
    queue_redraw()
    report()


func _draw() -> void:
    draw_rect(Rect2(0, 0, 480, 300), Color("142237"))
    draw_circle(player, 30, Color("68ddca"))
    if target != Vector2.ZERO:
        draw_arc(target, 38, 0, TAU, 48, Color("ffa040"), 4)


func report() -> void:
    var folder := OS.get_environment("CA_GAME_RESULTS")
    var gpu_type := RenderingServer.get_video_adapter_type()
    var data := {
        "build": build,
        "home": OS.get_environment("HOME"),
        "wayland": OS.get_environment("WAYLAND_DISPLAY"),
        "save": ProjectSettings.globalize_path("user://save.txt"),
        "display": DisplayServer.get_name(),
        "renderer": RenderingServer.get_current_rendering_method(),
        "driver": RenderingServer.get_current_rendering_driver_name(),
        "adapter": RenderingServer.get_video_adapter_name(),
        "hardware": gpu_type in [RenderingDevice.DEVICE_TYPE_INTEGRATED_GPU,
                                 RenderingDevice.DEVICE_TYPE_DISCRETE_GPU],
        "events": events,
        "player_x": player.x,
    }
    var file := FileAccess.open(folder.path_join("result.tmp"), FileAccess.WRITE)
    file.store_string(JSON.stringify(data, "", false, true))
    file.close()
    DirAccess.rename_absolute(folder.path_join("result.tmp"), folder.path_join("result.json"))
