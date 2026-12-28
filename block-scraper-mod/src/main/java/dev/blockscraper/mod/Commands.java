package dev.blockscraper.mod;

import java.lang.reflect.InvocationTargetException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.Duration;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.function.Predicate;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import com.mojang.blaze3d.platform.InputConstants;
import com.mojang.blaze3d.platform.NativeImage;
import com.mojang.blaze3d.platform.Window;

import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.Hud;
import net.minecraft.client.gui.components.AbstractWidget;
import net.minecraft.client.gui.components.EditBox;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.client.gui.screens.TitleScreen;
import net.minecraft.client.gui.screens.inventory.AbstractContainerScreen;
import net.minecraft.client.gui.screens.worldselection.WorldCreationUiState;
import net.minecraft.client.input.KeyEvent;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.commands.arguments.EntityAnchorArgument;
import net.minecraft.network.chat.Component;
import net.minecraft.util.Mth;
import net.minecraft.world.inventory.Slot;
import net.minecraft.world.phys.Vec3;

import org.lwjgl.sdl.SDLKeyboard;

import net.fabricmc.fabric.api.client.gametest.v1.TestInput;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestSingleplayerContext;
import net.fabricmc.fabric.api.client.gametest.v1.screenshot.TestScreenshotOptions;
import net.fabricmc.fabric.api.client.message.v1.ClientReceiveMessageEvents;
import net.fabricmc.fabric.api.client.screen.v1.Screens;
import net.fabricmc.fabric.impl.client.gametest.world.TestWorldSaveImpl;
import net.fabricmc.loader.api.FabricLoader;

import dev.blockscraper.core.CommandException;
import dev.blockscraper.core.Png;
import dev.blockscraper.core.Request;

/** Executes one command at a time on the client gametest thread. Every method returns once the game has caught up. */
final class Commands {
	private static final Duration RESOURCE_RELOAD_TIMEOUT = Duration.ofSeconds(120);

	private final ClientGameTestContext context;
	private final TestInput input;
	private TestSingleplayerContext world;
	private String lastScreenId;
	private Map<String, String> lastScreenArgs = Map.of();
	private boolean quit;
	private boolean hudVisible = true;
	private final Recorder recorder;
	private final Problems problems = Problems.install();
	private final Deque<JsonObject> messages = new ArrayDeque<>();
	private final Set<InputConstants.Key> held = new HashSet<>();

	Commands(ClientGameTestContext context) {
		this.context = context;
		this.input = context.getInput();
		this.recorder = new Recorder(context);
		ClientReceiveMessageEvents.GAME.register((message, overlay) -> {
			if (!overlay) { // action bar texts are read in hearActionBar, which also sees `title ... actionbar`
				heard("chat", message.getString());
			}
		});
		ClientReceiveMessageEvents.CHAT.register((message, signed, sender, type, time) -> heard("chat", message.getString()));
		ClientReceiveMessageEvents.TITLE.register(message -> heard("title", message.getString()));
		ClientReceiveMessageEvents.SUBTITLE.register(message -> heard("subtitle", message.getString()));
	}

	boolean recording() {
		return recorder.active();
	}

	/** Every tick a command causes goes through here, so a recording sees it. */
	private void tick(int ticks) {
		for (int i = 0; i < ticks; i++) {
			recorder.tick(1);
			context.runOnClient(this::hearActionBar);
		}
	}

	private int actionBarTime;

	/** No Fabric event covers {@code /title ... actionbar}, so watch the HUD's countdown: it jumps up on a new text. */
	private void hearActionBar(Minecraft client) {
		int time = (Integer) hudField(client, "overlayMessageTime");
		if (time > actionBarTime && hudField(client, "overlayMessageString") instanceof Component text) {
			heard("actionbar", text.getString());
		}
		actionBarTime = time;
	}

	private static Object hudField(Minecraft client, String name) {
		return privateField(Hud.class, client.gui.hud, name);
	}

	/** Reads a non-public field. Names are stable in a dev client: Minecraft 26.x isn't obfuscated. */
	private static Object privateField(Class<?> owner, Object target, String name) {
		try {
			var f = owner.getDeclaredField(name);
			f.setAccessible(true);
			return f.get(target);
		} catch (ReflectiveOperationException e) {
			throw new CommandException("can't read " + owner.getSimpleName() + "." + name + ": " + e, e);
		}
	}

	boolean quitRequested() {
		return quit;
	}

	JsonElement run(Request r) throws Exception {
		return switch (r.cmd()) {
			case "ping" -> new JsonPrimitive("pong");
			case "status" -> status();
			case "screens" -> screens();
			case "open" -> open(r.string("id"), toMap(r.object("args")));
			case "reopen" -> reopen();
			case "close" -> close();
			case "size" -> size(r.integer("width"), r.integer("height"));
			case "scale" -> scale(r.integer("scale"));
			case "lang" -> lang(r.string("code"));
			case "render-distance" -> renderDistance(r.integer("chunks"));
			case "world" -> r.args().has("save") ? openSave(Path.of(r.string("save"))) : world(r.flag("normal"), r.flag("creative"), r.flag("cheats"));
			case "command" -> command(r.string("text"));
			case "leave" -> leave();
			case "hud" -> hud(r.flag("on"));
			case "hover" -> hover(r.decimal("x"), r.decimal("y"), r.integer("ticks", 0));
			case "click" -> r.args().has("slot") ? clickSlot(r.integer("slot"), r.integer("button", 0), r.integer("ticks", 0))
					: r.args().has("text")
					? clickText(r.string("text"), r.integer("button", 0), r.integer("ticks", 0))
					: click(r.decimal("x"), r.decimal("y"), r.integer("button", 0), r.integer("ticks", 0));
			case "mouse" -> mouse(r.string("action"), r.integer("button", 0));
			case "key" -> key(r.string("key"), r.integer("ticks", 0));
			case "type" -> type(r.string("text"), r.integer("delay", 0));
			case "wait" -> waitTicks(r.integer("ticks"));
			case "wait-for" -> waitFor(r);
			case "hold" -> hold(r.string("key"));
			case "release" -> release(r.string("key"));
			case "look" -> r.args().has("at")
					? lookAt(r.string("at"), r.integer("ticks", 0))
					: look(r.decimal("yaw"), r.decimal("pitch"), r.integer("ticks", 0));
			case "scroll" -> scroll(r.decimal("amount"));
			case "player" -> context.computeOnClient(WorldTools::player);
			case "messages" -> messages(r.flag("clear"));
			case "problems" -> problems(r.flag("clear"));
			case "datapack" -> datapack(Path.of(r.string("path")));
			case "record-start" -> recorder.start(Path.of(r.string("dir")), r.integer("fps", 20), r.flag("cursor"));
			case "record-stop" -> recorder.stop();
			case "record-status" -> recorder.describe();
			case "record-abort" -> {
				recorder.abandon();
				yield recorder.describe();
			}
			case "shot" -> shot(r);
			case "widgets" -> widgets();
			case "reload" -> reload(r.flag("resources"), r.flag("noReopen"));
			case "quit" -> {
				quit = true;
				yield new JsonPrimitive("bye");
			}
			default -> throw new CommandException("unknown command '" + r.cmd() + "'");
		};
	}

	// --- state -------------------------------------------------------------------------------------------------

	private JsonElement status() {
		JsonObject o = new JsonObject();
		o.addProperty("block-scraper", version("block-scraper"));
		o.addProperty("minecraft", version("minecraft"));
		o.addProperty("pid", ProcessHandle.current().pid());
		context.runOnClient(client -> {
			Window w = client.getWindow();
			Screen screen = client.gui.screen();
			o.addProperty("screen", screen == null ? null : screen.getClass().getName());
			o.addProperty("screenTitle", screen == null ? null : screen.getTitle().getString());
			o.addProperty("width", w.getWidth());
			o.addProperty("height", w.getHeight());
			o.addProperty("guiWidth", w.getGuiScaledWidth());
			o.addProperty("guiHeight", w.getGuiScaledHeight());
			o.addProperty("guiScale", String.valueOf(w.getGuiScale()));
			o.addProperty("guiScaleSetting", client.options.guiScale().get());
			o.addProperty("lang", client.options.languageCode);
			o.addProperty("renderDistance", client.options.renderDistance().get());
			o.addProperty("inWorld", client.level != null);
			o.addProperty("hud", hudVisible);
		});
		o.addProperty("lastOpen", lastScreenId);
		o.addProperty("recording", recorder.active());
		o.addProperty("hotReload", Agent.describe());
		return o;
	}

	private JsonElement screens() {
		JsonArray a = new JsonArray();
		ScreenRegistry.all().keySet().forEach(a::add);
		return a;
	}

	// --- screens -----------------------------------------------------------------------------------------------

	private JsonElement open(String id, Map<String, String> args) {
		BlockScraper.ScreenFactory factory = ScreenRegistry.resolve(id);
		String opened = context.computeOnClient(client -> {
			Screen screen;
			try {
				screen = factory.create(new BlockScraper.ScreenArgs(ScreenRegistry.defaultParent(client), args));
			} catch (CommandException e) {
				throw e;
			} catch (Exception e) {
				BlockScraperSession.LOGGER.error("screen factory for '{}' failed", id, e);
				throw new CommandException("screen '" + id + "' failed to build: " + e, e);
			}
			client.gui.setScreen(screen);
			Screen now = client.gui.screen();
			return now == null ? null : now.getClass().getName();
		});
		lastScreenId = id;
		lastScreenArgs = args;
		tick(1);
		JsonObject o = new JsonObject();
		o.addProperty("screen", opened);
		return o;
	}

	private JsonElement reopen() {
		if (lastScreenId == null) {
			throw new CommandException("nothing to reopen: use `open <id>` first");
		}
		return open(lastScreenId, lastScreenArgs);
	}

	private JsonElement close() {
		context.runOnClient(client -> client.gui.setScreen(null));
		tick(1);
		return screenName();
	}

	// --- window ------------------------------------------------------------------------------------------------

	void applyInitialSize(String spec) {
		String[] parts = spec.toLowerCase(Locale.ROOT).split("x");
		if (parts.length == 2) {
			size(Integer.parseInt(parts[0].trim()), Integer.parseInt(parts[1].trim()));
		}
	}

	private JsonElement size(int width, int height) {
		if (width < 64 || height < 64 || width > 8192 || height > 8192) {
			throw new CommandException("size must be between 64x64 and 8192x8192");
		}
		input.resizeWindow(width, height);
		tick(1);
		return context.computeOnClient(client -> {
			JsonObject o = new JsonObject();
			o.addProperty("width", client.getWindow().getWidth());
			o.addProperty("height", client.getWindow().getHeight());
			o.addProperty("guiWidth", client.getWindow().getGuiScaledWidth());
			o.addProperty("guiHeight", client.getWindow().getGuiScaledHeight());
			return o;
		});
	}

	private JsonElement scale(int scale) {
		if (scale < 0) {
			throw new CommandException("scale must be 0 (auto) or positive");
		}
		JsonObject o = context.computeOnClient(client -> {
			client.options.guiScale().set(scale);
			if (client.options.guiScale().get() != scale) {
				throw new CommandException("gui scale " + scale + " is not available at this window size");
			}
			client.resizeGui();
			JsonObject r = new JsonObject();
			r.addProperty("guiScale", String.valueOf(client.getWindow().getGuiScale()));
			r.addProperty("guiWidth", client.getWindow().getGuiScaledWidth());
			r.addProperty("guiHeight", client.getWindow().getGuiScaledHeight());
			return r;
		});
		tick(1);
		return o;
	}

	/** Chunks rendered around the camera; in a world the integrated server follows it on its next tick. */
	private JsonElement renderDistance(int chunks) {
		if (chunks < 2 || chunks > 32) {
			throw new CommandException("render distance must be 2-32 chunks");
		}
		int set = context.computeOnClient(client -> {
			client.options.renderDistance().set(chunks);
			return client.options.renderDistance().get();
		});
		tick(1);
		if (set != chunks) {
			throw new CommandException("render distance " + chunks + " is not available here (max " + set + ")");
		}
		return new JsonPrimitive(set);
	}

	private JsonElement lang(String code) {
		CompletableFuture<?> reload = context.computeOnClient(client -> {
			if (client.getLanguageManager().getLanguage(code) == null) {
				throw new CommandException("unknown language '" + code + "' (codes look like en_us, de_de, ja_jp)");
			}
			client.getLanguageManager().setSelected(code);
			client.options.languageCode = code;
			return client.reloadResourcePacks();
		});
		awaitResourceReload(reload);
		return new JsonPrimitive(code);
	}

	/** 26.3 has no public HUD-hidden flag, so toggle it the way a player does: F1. block-scraper tracks the state. */
	private JsonElement hud(boolean on) {
		if (on != hudVisible) {
			InputConstants.Key f1 = InputConstants.getKey("key.keyboard.f1");
			input.holdKey(f1);
			tick(1);
			input.releaseKey(f1);
			hudVisible = on;
		}
		tick(1);
		return new JsonPrimitive(on);
	}

	// --- world -------------------------------------------------------------------------------------------------

	private JsonElement world(boolean normal, boolean creative, boolean cheats) {
		if (world == null) {
			// Join and wait for chunks at Fabric's 5-chunk distance (rendering grows with its square, and is slow
			// under llvmpipe), then go back to the session's distance: farther chunks fill in on later ticks.
			int target = context.computeOnClient(client -> client.options.renderDistance().get());
			context.runOnClient(client -> client.options.renderDistance().set(Math.min(target, JOIN_RENDER_DISTANCE)));
			try {
				// Consistent settings = flat, seed 1, no mobs, frozen time and weather.
				world = context.worldBuilder().setUseConsistentSettings(!normal).adjustSettings(s -> {
					if (creative) {
						s.setGameMode(WorldCreationUiState.SelectedGameMode.CREATIVE);
					}
					if (creative || cheats) {
						s.setAllowCommands(true);
					}
				}).create();
				world.getConnection().waitForChunksRender();
			} finally {
				context.runOnClient(client -> client.options.renderDistance().set(target));
			}
		}
		JsonObject o = new JsonObject();
		o.addProperty("save", world.getWorldSave().getSaveDirectory().toString());
		o.addProperty("screen", currentScreen());
		return o;
	}

	private static final int JOIN_RENDER_DISTANCE = 5;

	/** Copies an existing world save into this client's saves folder and joins the copy; the original isn't touched. */
	private JsonElement openSave(Path source) throws Exception {
		if (world != null) {
			throw new CommandException("already in a world (run `leave` first)");
		}
		if (!Files.isRegularFile(source.resolve("level.dat"))) {
			throw new CommandException(source + " is not a world save: it has no level.dat");
		}
		Path saves = context.computeOnClient(client -> client.getLevelSource().getBaseDir());
		Path copy = WorldTools.copySave(source, saves);
		int target = context.computeOnClient(client -> client.options.renderDistance().get());
		context.runOnClient(client -> client.options.renderDistance().set(Math.min(target, JOIN_RENDER_DISTANCE)));
		try {
			world = new TestWorldSaveImpl(context, copy).open();
			world.getConnection().waitForChunksRender();
		} finally {
			context.runOnClient(client -> client.options.renderDistance().set(target));
		}
		JsonObject o = new JsonObject();
		o.addProperty("save", copy.toString());
		o.addProperty("screen", currentScreen());
		return o;
	}

	/** Runs a command on the integrated server with full permissions, e.g. {@code gamemode creative @a}. */
	private JsonElement command(String text) {
		requireWorld();
		String command = text.startsWith("/") ? text.substring(1) : text;
		JsonObject result = world.getServer().computeOnServer(server -> WorldTools.runCommand(server, command));
		tick(1);
		return result;
	}

	private void requireWorld() {
		if (world == null) {
			throw new CommandException("not in a world (run `world` first)");
		}
	}

	/** Installs (or updates) a datapack in the current world, reloads, and reports what Minecraft complained about. */
	private JsonElement datapack(Path source) throws Exception {
		requireWorld();
		long mark = problems.mark();
		Path save = world.getServer().computeOnServer(WorldTools::saveDirectory);
		String id = WorldTools.install(source, save);
		CompletableFuture<Void> reload = world.getServer().computeOnServer(server -> WorldTools.enable(server, id));
		waitUntil(client -> reload.isDone(), RESOURCE_RELOAD_TIMEOUT, "datapack reload");
		if (reload.isCompletedExceptionally()) {
			String why;
			try {
				reload.join();
				why = "unknown";
			} catch (RuntimeException e) {
				why = String.valueOf(e.getCause() == null ? e : e.getCause());
			}
			throw new CommandException("datapack " + id + " failed to load, the old data is still active: " + why
					+ "\n" + describeProblems(problems.since(mark)));
		}
		tick(2); // #minecraft:load functions run on the next server tick
		JsonObject o = new JsonObject();
		o.addProperty("pack", id);
		String format = world.getServer().computeOnServer(server -> WorldTools.compatibility(server, id));
		o.addProperty("format", format);
		o.add("problems", problems.since(mark));
		return o;
	}

	private static String describeProblems(JsonArray list) {
		StringBuilder b = new StringBuilder();
		list.forEach(e -> b.append(e.getAsJsonObject().get("level").getAsString()).append(": ")
				.append(e.getAsJsonObject().get("message").getAsString()).append('\n'));
		return b.toString().trim();
	}

	private JsonElement problems(boolean clear) {
		JsonArray a = problems.since(0);
		if (clear) {
			problems.clear();
		}
		return a;
	}

	private static final int MESSAGE_LIMIT = 200;

	private void heard(String kind, String text) {
		JsonObject o = new JsonObject();
		o.addProperty("kind", kind);
		o.addProperty("text", text);
		synchronized (messages) {
			messages.add(o);
			if (messages.size() > MESSAGE_LIMIT) {
				messages.remove();
			}
		}
	}

	private JsonElement messages(boolean clear) {
		JsonArray a = new JsonArray();
		synchronized (messages) {
			messages.forEach(a::add);
			if (clear) {
				messages.clear();
			}
		}
		return a;
	}

	private JsonElement leave() {
		if (world == null) {
			throw new CommandException("not in a world");
		}
		releaseAll();
		world.close();
		world = null;
		return screenName();
	}

	// --- input -------------------------------------------------------------------------------------------------

	/** Moves the cursor to GUI coordinates (the ones widgets use), whatever the GUI scale or window DPI. */
	private JsonElement hover(double x, double y, int ticks) {
		if (ticks > 0) {
			double[] from = context.computeOnClient(client -> new double[] {
				client.mouseHandler.getScaledXPos(client.getWindow()), client.mouseHandler.getScaledYPos(client.getWindow())});
			for (int i = 1; i < ticks; i++) {
				double t = Mth.smoothstep((float) i / ticks);
				moveTo(from[0] + (x - from[0]) * t, from[1] + (y - from[1]) * t);
			}
		}
		moveTo(x, y);
		JsonObject o = new JsonObject();
		o.add("widget", widgetAt(x, y));
		return o;
	}

	private void moveTo(double x, double y) {
		double[] window = context.computeOnClient(client -> {
			Window w = client.getWindow();
			return new double[] {
				x * w.getScreenWidth() / w.getGuiScaledWidth(),
				y * w.getScreenHeight() / w.getGuiScaledHeight()
			};
		});
		input.setCursorPos(window[0], window[1]);
		tick(1);
	}

	private JsonElement click(double x, double y, int button, int ticks) {
		JsonObject o = hover(x, y, ticks).getAsJsonObject();
		String before = textAt(x, y);
		recorder.clicked(x, y);
		input.holdMouse(mouseButton(button));
		tick(1);
		input.releaseMouse(mouseButton(button));
		JsonObject target = new JsonObject();
		target.addProperty("textBefore", before);
		target.addProperty("textAfter", textAt(x, y));
		o.add("target", target);
		o.addProperty("screen", currentScreen());
		return o;
	}

	/** Press or release a mouse button at the current cursor; moving the cursor (hover) while held drags. */
	private JsonElement mouse(String action, int button) {
		switch (action) {
			case "down" -> input.holdMouse(mouseButton(button));
			case "up" -> input.releaseMouse(mouseButton(button));
			default -> throw new CommandException("mouse action must be down or up");
		}
		tick(1);
		return screenName();
	}

	/** CLI buttons are 0 left, 1 right, 2 middle. 26.3 uses SDL3, whose button numbers start at 1. */
	private static int mouseButton(int button) {
		return switch (button) {
			case 0 -> InputConstants.MOUSE_BUTTON_LEFT;
			case 1 -> InputConstants.MOUSE_BUTTON_RIGHT;
			case 2 -> InputConstants.MOUSE_BUTTON_MIDDLE;
			default -> throw new CommandException("button must be 0 (left), 1 (right) or 2 (middle)");
		};
	}

	private String textAt(double x, double y) {
		JsonElement w = widgetAt(x, y);
		return w != null && w.isJsonObject() ? w.getAsJsonObject().get("text").getAsString() : null;
	}

	private JsonElement clickText(String text, int button, int ticks) {
		JsonArray all = widgets().getAsJsonObject().getAsJsonArray("widgets");
		List<String> seen = new ArrayList<>();
		for (JsonElement e : all) {
			JsonObject w = e.getAsJsonObject();
			String message = w.has("text") && !w.get("text").isJsonNull() ? w.get("text").getAsString() : "";
			seen.add(message);
			if (message.equals(text) && w.get("visible").getAsBoolean()) {
				double cx = w.get("x").getAsInt() + w.get("w").getAsInt() / 2.0;
				double cy = w.get("y").getAsInt() + w.get("h").getAsInt() / 2.0;
				return click(cx, cy, button, ticks);
			}
		}
		throw new CommandException("no visible widget with text '" + text + "'. Widgets: " + seen);
	}

	private JsonElement clickSlot(int slot, int button, int ticks) {
		for (JsonElement e : slots()) {
			JsonObject s = e.getAsJsonObject();
			if (s.get("slot").getAsInt() == slot) {
				return click(s.get("x").getAsInt() + 8, s.get("y").getAsInt() + 8, button, ticks);
			}
		}
		throw new CommandException("no slot " + slot + " on this screen (`widgets` lists container slots)");
	}

	private JsonElement scroll(double amount) {
		input.scroll(amount);
		tick(1);
		return screenName();
	}

	/** Keys and mouse buttons that stay down until released, for movement and mining: {@code w}, {@code mouse.left}. */
	private JsonElement hold(String name) {
		InputConstants.Key key = inputKey(name);
		if (held.add(key)) {
			input.holdKey(key);
		}
		return heldKeys();
	}

	private JsonElement release(String name) {
		if (name.equals("all")) {
			releaseAll();
		} else {
			InputConstants.Key key = inputKey(name);
			if (!held.remove(key)) {
				throw new CommandException("'" + name + "' is not held");
			}
			input.releaseKey(key);
		}
		return heldKeys();
	}

	private void releaseAll() {
		held.forEach(input::releaseKey);
		held.clear();
	}

	private JsonElement heldKeys() {
		JsonArray a = new JsonArray();
		held.forEach(k -> a.add(k.getName().replaceFirst("^key\\.(keyboard\\.)?", "")));
		return a;
	}

	private static InputConstants.Key inputKey(String spec) {
		String name = spec.toLowerCase(Locale.ROOT);
		if (name.startsWith("mouse.")) {
			return InputConstants.Type.MOUSE.getOrCreate(switch (name) {
				case "mouse.left" -> InputConstants.MOUSE_BUTTON_LEFT;
				case "mouse.right" -> InputConstants.MOUSE_BUTTON_RIGHT;
				case "mouse.middle" -> InputConstants.MOUSE_BUTTON_MIDDLE;
				default -> throw new CommandException("unknown mouse button '" + name + "' (mouse.left, mouse.right, mouse.middle)");
			});
		}
		name = switch (name) {
			case "shift" -> "left.shift";
			case "ctrl", "control" -> "left.control";
			case "alt" -> "left.alt";
			default -> name;
		};
		InputConstants.Key key = InputConstants.getKey(name.startsWith("key.") ? name : "key.keyboard." + name);
		if (key == InputConstants.UNKNOWN) {
			throw new CommandException("unknown key '" + spec + "' (try w, space, shift, escape, enter, f1, mouse.left)");
		}
		return key;
	}

	/** Turns the player to a yaw and pitch, over {@code ticks} ticks if given (the short way round). */
	private JsonElement look(double yaw, double pitch, int ticks) {
		if (pitch < -90 || pitch > 90) {
			throw new CommandException("pitch must be between -90 (up) and 90 (down)");
		}
		float[] from = context.computeOnClient(client -> {
			LocalPlayer p = client.player;
			if (p == null) {
				throw new CommandException("not in a world (run `world` first)");
			}
			return new float[] {p.getYRot(), p.getXRot()};
		});
		float turn = Mth.wrapDegrees((float) yaw - from[0]);
		int steps = Math.max(1, ticks);
		for (int i = 1; i <= steps; i++) {
			float t = Mth.smoothstep((float) i / steps);
			input.lookAt(from[0] + turn * t, from[1] + ((float) pitch - from[1]) * t);
			tick(1);
		}
		return context.computeOnClient(WorldTools::player);
	}

	private JsonElement lookAt(String at, int ticks) {
		String[] xyz = at.trim().split("[ ,]+");
		double[] angles;
		try {
			Vec3 target = new Vec3(Double.parseDouble(xyz[0]), Double.parseDouble(xyz[1]), Double.parseDouble(xyz[2]));
			angles = context.computeOnClient(client -> {
				if (client.player == null) {
					throw new CommandException("not in a world (run `world` first)");
				}
				Vec3 d = target.subtract(EntityAnchorArgument.Anchor.EYES.apply(client.player));
				return new double[] {Math.toDegrees(Math.atan2(d.z, d.x)) - 90,
						-Math.toDegrees(Math.atan2(d.y, Math.hypot(d.x, d.z)))};
			});
		} catch (NumberFormatException | ArrayIndexOutOfBoundsException e) {
			throw new CommandException("expected a position like '10 -59 4', got '" + at + "'");
		}
		return look(angles[0], angles[1], ticks);
	}

	/** Ticks until a condition holds, instead of guessing a {@code wait}. */
	private JsonElement waitFor(Request r) {
		int timeout = r.integer("timeout", 200);
		String kind = r.string("kind");
		String value = r.string("value", "");
		if (kind.equals("command")) {
			requireWorld();
		}
		for (int ticks = 0; ; ticks++) {
			boolean met = switch (kind) {
				case "text" -> hasText(value);
				case "no-text" -> !hasText(value);
				case "screen" -> value.equals("none") ? currentScreen() == null
						: currentScreen() != null && currentScreen().contains(value);
				case "message" -> {
					synchronized (messages) {
						yield messages.stream().anyMatch(m -> m.get("text").getAsString().contains(value));
					}
				}
				case "command" -> new JsonPrimitive(true).equals(
						world.getServer().computeOnServer(server -> WorldTools.runCommand(server, value)).get("success"));
				default -> throw new CommandException("unknown condition '" + kind + "'");
			};
			if (met) {
				JsonObject o = new JsonObject();
				o.addProperty("ticks", ticks);
				return o;
			}
			if (ticks >= timeout) {
				throw new CommandException("waited " + timeout + " ticks but " + kind + " '" + value + "' never happened");
			}
			tick(1);
		}
	}

	private boolean hasText(String text) {
		for (JsonElement e : widgets().getAsJsonObject().getAsJsonArray("widgets")) {
			JsonObject w = e.getAsJsonObject();
			if (w.get("visible").getAsBoolean() && w.get("text").getAsString().contains(text)) {
				return true;
			}
		}
		return false;
	}

	// SDL_Keymod bits (left keys), which 26.3 KeyEvent.modifiers() uses.
	private static final int MOD_SHIFT = 0x0001;
	private static final int MOD_CTRL = 0x0040;
	private static final int MOD_ALT = 0x0100;

	/** Key names are vanilla's ({@code escape}, {@code enter}, {@code tab}, {@code a}, {@code f3}), with optional {@code ctrl+}, {@code shift+}, {@code alt+}. */
	private JsonElement key(String spec, int ticks) {
		if (ticks > 0) {
			InputConstants.Key single = inputKey(spec);
			input.holdKey(single);
			try {
				tick(ticks);
			} finally {
				input.releaseKey(single);
			}
			tick(1);
			return screenName();
		}
		String[] parts = spec.toLowerCase(Locale.ROOT).split("\\+");
		String name = parts[parts.length - 1];
		InputConstants.Key key = InputConstants.getKey(name.startsWith("key.") ? name : "key.keyboard." + name);
		if (key == InputConstants.UNKNOWN) {
			throw new CommandException("unknown key '" + name + "' (try escape, enter, tab, backspace, left, a, f1)");
		}
		List<Runnable> release = new ArrayList<>();
		int modifiers = 0;
		for (int i = 0; i < parts.length - 1; i++) {
			switch (parts[i]) {
				case "ctrl", "control", "cmd" -> {
					input.holdControl();
					release.add(input::releaseControl);
					modifiers |= MOD_CTRL;
				}
				case "shift" -> {
					input.holdShift();
					release.add(input::releaseShift);
					modifiers |= MOD_SHIFT;
				}
				case "alt" -> {
					input.holdAlt();
					release.add(input::releaseAlt);
					modifiers |= MOD_ALT;
				}
				default -> throw new CommandException("unknown modifier '" + parts[i] + "' (ctrl, shift, alt)");
			}
		}
		try {
			// Fabric's TestInput always sends KeyEvents with modifiers = 0, so widgets never see ctrl+a and the
			// like. With modifiers and a screen open, hand the screen a KeyEvent that carries them.
			int mods = modifiers;
			boolean sent = mods != 0 && context.computeOnClient(client -> {
				Screen screen = client.gui.screen();
				if (screen == null) {
					return false;
				}
				KeyEvent event = new KeyEvent(key.getValue(), SDLKeyboard.SDL_GetKeyFromScancode(key.getValue(), (short) 0, false), mods, false);
				screen.keyPressed(event);
				screen.keyReleased(event);
				return true;
			});
			if (!sent) {
				input.holdKey(key);
				tick(1);
				input.releaseKey(key);
			}
		} finally {
			release.forEach(Runnable::run);
		}
		tick(1);
		return screenName();
	}

	private JsonElement type(String text, int delay) {
		if (delay > 0) {
			text.codePoints().forEach(c -> {
				input.typeChar(c);
				tick(delay);
			});
		} else {
			input.typeChars(text);
			tick(1);
		}
		return new JsonPrimitive(text);
	}

	private JsonElement waitTicks(int ticks) {
		if (ticks < 0 || ticks > 20 * 60 * 10) {
			throw new CommandException("ticks must be between 0 and 12000");
		}
		tick(ticks);
		return new JsonPrimitive(ticks);
	}

	// --- output ------------------------------------------------------------------------------------------------

	private JsonElement shot(Request r) throws Exception {
		Path path = Path.of(r.string("path"));
		int waitTicks = r.integer("wait", 2);
		int width = r.integer("width", 0);
		int height = r.integer("height", 0);
		if (recorder.active() && width > 0) {
			throw new CommandException("shot can't resize the window during a recording");
		}
		long start = System.nanoTime();
		Path out = path.toAbsolutePath().normalize();
		Files.createDirectories(out.getParent());
		if (waitTicks > 0) {
			tick(waitTicks);
		}
		context.runOnClient(client -> client.gui.toastManager().clear());

		String fileName = out.getFileName().toString();
		String name = fileName.endsWith(".png") ? fileName.substring(0, fileName.length() - 4) : fileName;
		TestScreenshotOptions options = TestScreenshotOptions.of(name).disableCounterPrefix().withDestinationDir(out.getParent());
		int[] crop = null;
		// TestScreenshotOptions.withSize only changes the render target, so the GUI keeps its old layout and the
		// shot is a crop. Resize the window instead (the screen re-lays itself out), then put it back.
		int[] previous = null;
		if (width > 0 && height > 0) {
			previous = context.computeOnClient(client -> new int[] {client.getWindow().getWidth(), client.getWindow().getHeight()});
			size(width, height);
			tick(Math.max(1, waitTicks));
		}
		Path saved;
		try {
			crop = region(r); // before the shot, so a missing widget fails without leaving a file
			if (recorder.active()) {
				recorder.shot(out);
				saved = out;
			} else {
				saved = context.takeScreenshot(options);
			}
		} finally {
			if (previous != null) {
				size(previous[0], previous[1]);
			}
		}
		if (!saved.toAbsolutePath().normalize().equals(out)) {
			Files.move(saved, out, StandardCopyOption.REPLACE_EXISTING);
		}

		if (crop != null) {
			crop(out, crop);
		}

		Png.Size size = Png.size(out);
		JsonObject o = new JsonObject();
		o.addProperty("path", out.toString());
		o.addProperty("width", size.width());
		o.addProperty("height", size.height());
		o.addProperty("screen", currentScreen());
		o.addProperty("millis", (System.nanoTime() - start) / 1_000_000);
		return o;
	}

	/** The part of the frame to keep, in pixels {x, y, w, h}: a GUI-coordinate region, a widget's text or a slot. */
	private int[] region(Request r) {
		double x;
		double y;
		double w;
		double h;
		int padding = r.integer("padding", 0);
		if (r.args().has("region")) {
			JsonArray a = r.args().getAsJsonArray("region");
			x = a.get(0).getAsDouble();
			y = a.get(1).getAsDouble();
			w = a.get(2).getAsDouble();
			h = a.get(3).getAsDouble();
		} else if (r.args().has("text")) {
			JsonObject found = null;
			for (JsonElement e : widgets().getAsJsonObject().getAsJsonArray("widgets")) {
				JsonObject o = e.getAsJsonObject();
				if (found == null && o.get("visible").getAsBoolean() && o.get("text").getAsString().equals(r.string("text"))) {
					found = o;
				}
			}
			if (found == null) {
				throw new CommandException("no visible widget with text '" + r.string("text") + "'");
			}
			x = found.get("x").getAsInt();
			y = found.get("y").getAsInt();
			w = found.get("w").getAsInt();
			h = found.get("h").getAsInt();
		} else {
			return null;
		}
		return context.computeOnClient(client -> {
			Window window = client.getWindow();
			double scale = window.getGuiScale(); // not width / guiWidth: the GUI size is rounded up
			int left = Math.clamp((int) Math.floor((x - padding) * scale), 0, window.getWidth());
			int top = Math.clamp((int) Math.floor((y - padding) * scale), 0, window.getHeight());
			int right = Math.clamp((int) Math.ceil((x + w + padding) * scale), 0, window.getWidth());
			int bottom = Math.clamp((int) Math.ceil((y + h + padding) * scale), 0, window.getHeight());
			if (right <= left || bottom <= top) {
				throw new CommandException("the region is outside the window");
			}
			return new int[] {left, top, right - left, bottom - top};
		});
	}

	private static void crop(Path png, int[] c) throws Exception {
		try (NativeImage full = NativeImage.read(Files.readAllBytes(png)); NativeImage part = new NativeImage(c[2], c[3], false)) {
			for (int y = 0; y < c[3]; y++) {
				for (int x = 0; x < c[2]; x++) {
					part.setPixel(x, y, full.getPixel(c[0] + x, c[1] + y));
				}
			}
			part.writeToFile(png);
		}
	}

	/** Slots of the open container screen (chests, inventories), with GUI coordinates of their top-left corner. */
	private JsonArray slots() {
		return context.computeOnClient(client -> {
			JsonArray a = new JsonArray();
			if (client.gui.screen() instanceof AbstractContainerScreen<?> screen) {
				int left = (Integer) privateField(AbstractContainerScreen.class, screen, "leftPos");
				int top = (Integer) privateField(AbstractContainerScreen.class, screen, "topPos");
				for (Slot s : screen.getMenu().slots) {
					if (!s.isActive()) {
						continue;
					}
					JsonObject o = s.getItem().isEmpty() ? new JsonObject() : WorldTools.item(s.getItem());
					o.addProperty("slot", s.index);
					o.addProperty("x", left + s.x);
					o.addProperty("y", top + s.y);
					a.add(o);
				}
			}
			return a;
		});
	}

	private JsonElement widgets() {
		JsonObject result = widgetList();
		JsonArray slots = slots();
		if (!slots.isEmpty()) {
			result.add("slots", slots);
		}
		return result;
	}

	private JsonObject widgetList() {
		return context.computeOnClient(client -> {
			JsonObject o = new JsonObject();
			Screen screen = client.gui.screen();
			o.addProperty("screen", screen == null ? null : screen.getClass().getName());
			o.addProperty("guiWidth", client.getWindow().getGuiScaledWidth());
			o.addProperty("guiHeight", client.getWindow().getGuiScaledHeight());
			JsonArray list = new JsonArray();
			if (screen != null) {
				for (AbstractWidget w : Screens.getWidgets(screen)) {
					list.add(describe(w));
				}
			}
			o.add("widgets", list);
			return o;
		});
	}

	private static JsonObject describe(AbstractWidget w) {
		JsonObject o = new JsonObject();
		o.addProperty("class", w.getClass().getName());
		o.addProperty("x", w.getX());
		o.addProperty("y", w.getY());
		o.addProperty("w", w.getWidth());
		o.addProperty("h", w.getHeight());
		o.addProperty("text", w.getMessage().getString());
		o.addProperty("active", w.active);
		o.addProperty("visible", w.isVisible());
		o.addProperty("focused", w.isFocused());
		o.addProperty("hovered", w.isHovered());
		if (w instanceof EditBox box) {
			o.addProperty("value", box.getValue());
		}
		return o;
	}

	private JsonElement widgetAt(double x, double y) {
		for (JsonElement e : widgets().getAsJsonObject().getAsJsonArray("widgets")) {
			JsonObject w = e.getAsJsonObject();
			int wx = w.get("x").getAsInt();
			int wy = w.get("y").getAsInt();
			if (w.get("visible").getAsBoolean() && x >= wx && y >= wy && x < wx + w.get("w").getAsInt() && y < wy + w.get("h").getAsInt()) {
				return w;
			}
		}
		return null;
	}

	// --- hot reload --------------------------------------------------------------------------------------------

	private JsonElement reload(boolean resources, boolean noReopen) {
		Map<String, List<String>> report = Agent.reload();
		List<String> error = report.getOrDefault("error", List.of());
		if (!error.isEmpty()) {
			throw new CommandException(error.get(0));
		}
		ScreenRegistry.loadPlugins(); // picks up edited registrations
		if (resources) {
			awaitResourceReload(context.computeOnClient(Minecraft::reloadResourcePacks));
		}
		JsonObject o = new JsonObject();
		o.add("redefined", toArray(report.get("redefined")));
		o.add("pending", toArray(report.get("pending")));
		o.addProperty("resources", resources);
		if (!noReopen && lastScreenId != null) {
			o.add("reopened", open(lastScreenId, lastScreenArgs));
		}
		return o;
	}

	private void awaitResourceReload(CompletableFuture<?> reload) {
		// The loading overlay fades out on wall-clock time after the reload itself finishes.
		waitUntil(client -> reload.isDone() && client.gui.overlay() == null, RESOURCE_RELOAD_TIMEOUT, "resource reload");
		if (reload.isCompletedExceptionally()) {
			reload.join(); // rethrows the failure
		}
	}

	// --- helpers -----------------------------------------------------------------------------------------------

	private void waitUntil(Predicate<Minecraft> done, Duration timeout, String what) {
		long deadline = System.nanoTime() + timeout.toNanos();
		while (!context.computeOnClient(done::test)) {
			if (System.nanoTime() > deadline) {
				throw new CommandException(what + " did not finish within " + timeout.toSeconds() + "s");
			}
			context.waitTick(); // loading isn't part of a recording
		}
	}

	private JsonElement screenName() {
		String name = currentScreen();
		return name == null ? JsonNull.INSTANCE : new JsonPrimitive(name);
	}

	private String currentScreen() {
		return context.computeOnClient(client -> {
			Screen s = client.gui.screen();
			return s == null ? null : s.getClass().getName();
		});
	}

	private static String version(String modId) {
		return FabricLoader.getInstance().getModContainer(modId)
				.map(c -> c.getMetadata().getVersion().getFriendlyString()).orElse("?");
	}

	private static Map<String, String> toMap(JsonObject o) {
		Map<String, String> m = new LinkedHashMap<>();
		o.entrySet().forEach(e -> m.put(e.getKey(), e.getValue().getAsString()));
		return m;
	}

	private static JsonArray toArray(List<String> list) {
		JsonArray a = new JsonArray();
		if (list != null) {
			list.forEach(a::add);
		}
		return a;
	}

	/** The gametest runner insists the game ends on the title screen with no world, so leave it that way. */
	void cleanUp() {
		try {
			recorder.abandon();
			releaseAll();
			if (world != null) {
				world.close();
				world = null;
			}
			context.runOnClient(client -> client.gui.setScreen(new TitleScreen()));
			if (!hudVisible) {
				hud(true);
			}
		} catch (Throwable t) {
			BlockScraperSession.LOGGER.warn("block-scraper cleanup failed", t);
		}
	}

	/** Reaches the hot-swap agent through the system class loader; the game's class loader has its own copy. */
	static final class Agent {
		private static final String CLASS = "dev.blockscraper.agent.HotSwapAgent";

		private Agent() {
		}

		private static Class<?> find() {
			try {
				Class<?> c = ClassLoader.getSystemClassLoader().loadClass(CLASS);
				return (Boolean) c.getMethod("isInstalled").invoke(null) ? c : null;
			} catch (ReflectiveOperationException e) {
				return null;
			}
		}

		static String describe() {
			Class<?> c = find();
			if (c == null) {
				return "unavailable (client not started with -javaagent:block-scraper-agent.jar)";
			}
			try {
				return (Boolean) c.getMethod("enhancedRedefinition").invoke(null)
						? "enhanced (methods and fields can change)" : "method bodies only";
			} catch (ReflectiveOperationException e) {
				return "unknown: " + e;
			}
		}

		@SuppressWarnings("unchecked")
		static Map<String, List<String>> reload() {
			Class<?> c = find();
			if (c == null) {
				throw new CommandException("hot reload unavailable: the client was not started with the block-scraper agent. Use `block-scraper start`, or `block-scraper restart`");
			}
			try {
				return (Map<String, List<String>>) c.getMethod("reload").invoke(null);
			} catch (InvocationTargetException e) {
				throw new CommandException("hot reload failed: " + e.getCause(), e.getCause());
			} catch (ReflectiveOperationException e) {
				throw new CommandException("hot reload failed: " + e, e);
			}
		}
	}
}
