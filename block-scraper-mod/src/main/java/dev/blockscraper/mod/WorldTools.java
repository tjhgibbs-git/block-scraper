package dev.blockscraper.mod;

import java.io.IOException;
import java.nio.file.FileVisitResult;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.StandardCopyOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CompletableFuture;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.mojang.brigadier.exceptions.CommandSyntaxException;

import net.minecraft.client.Minecraft;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.commands.CommandSource;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.commands.ParseContext;
import net.minecraft.network.chat.Component;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.packs.repository.Pack;
import net.minecraft.server.packs.repository.PackRepository;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.storage.LevelResource;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.EntityHitResult;
import net.minecraft.world.phys.HitResult;

import dev.blockscraper.core.CommandException;

/** Server commands, datapacks and player state: what a datapack or gameplay mod needs besides pictures. */
final class WorldTools {
	private WorldTools() {
	}

	// --- commands ----------------------------------------------------------------------------------------------

	/** Runs a command as the server and returns what it said. Call on the server thread. */
	static JsonObject runCommand(MinecraftServer server, String text) {
		List<String> output = new ArrayList<>();
		// A command can report several results (e.g. `execute as @a run ...`); it worked if any of them did. A function
		// without `return` reports none, so null means "ran, no result".
		Boolean[] success = new Boolean[1];
		Integer[] value = new Integer[1];
		CommandSourceStack source = server.createCommandSourceStack().withSource(new CommandSource() {
			@Override
			public void sendSystemMessage(Component message) {
				output.add(message.getString());
			}

			@Override
			public boolean acceptsSuccess() {
				return true;
			}

			@Override
			public boolean acceptsFailure() {
				return true;
			}

			@Override
			public boolean shouldInformAdmins() {
				return false;
			}
		}).withCallback((ok, result) -> {
			success[0] = ok || Boolean.TRUE.equals(success[0]);
			value[0] = result;
		});
		try {
			server.getCommands().parseBox().parse(text, ParseContext.of(source)).unpack();
		} catch (CommandSyntaxException e) {
			throw new CommandException("bad command '" + text + "': " + e.getMessage());
		}
		server.getCommands().performPrefixedCommand(source, text);

		JsonObject o = new JsonObject();
		o.addProperty("command", text);
		o.addProperty("success", success[0]);
		o.addProperty("result", value[0]);
		JsonArray lines = new JsonArray();
		output.forEach(lines::add);
		o.add("output", lines);
		return o;
	}

	// --- datapacks ---------------------------------------------------------------------------------------------

	/** Copies a datapack folder or zip into the world, replacing an earlier copy. Returns its pack id. */
	static String install(Path source, Path save) throws IOException {
		Path from = source.toAbsolutePath().normalize();
		String name = from.getFileName().toString();
		boolean zip = Files.isRegularFile(from) && name.endsWith(".zip");
		if (!zip && !Files.isRegularFile(from.resolve("pack.mcmeta"))) {
			throw new CommandException(from + " is not a datapack: expected a folder with pack.mcmeta in it, or a .zip");
		}
		Path to = save.resolve("datapacks").resolve(name);
		if (to.toAbsolutePath().normalize().startsWith(from)) {
			throw new CommandException(from + " contains the world save it would be copied into");
		}
		Files.createDirectories(to.getParent());
		deleteTree(to);
		if (zip) {
			Files.copy(from, to);
		} else {
			copyTree(from, to);
		}
		return "file/" + name;
	}

	/** Rescans packs, enables {@code id} on top of what is enabled already and starts reloading. Server thread. */
	static CompletableFuture<Void> enable(MinecraftServer server, String id) {
		PackRepository packs = server.getPackRepository();
		packs.reload();
		if (!packs.isAvailable(id)) {
			throw new CommandException("Minecraft does not recognise " + id + " as a datapack: check pack.mcmeta");
		}
		Set<String> selected = new LinkedHashSet<>(packs.getSelectedIds());
		selected.add(id);
		return server.reloadResources(selected);
	}

	static String compatibility(MinecraftServer server, String id) {
		Pack pack = server.getPackRepository().getPack(id);
		return pack == null ? "missing" : pack.getCompatibility().name().toLowerCase(java.util.Locale.ROOT);
	}

	static Path saveDirectory(MinecraftServer server) {
		return server.getWorldPath(LevelResource.DATAPACK_DIR).getParent();
	}

	/** Copies a world into {@code saves}, replacing only an earlier copy made here. */
	static Path copySave(Path source, Path saves) throws IOException {
		Path from = source.toAbsolutePath().normalize();
		Path to = saves.toAbsolutePath().normalize().resolve("block-scraper-copy-" + from.getFileName());
		if (to.startsWith(from) || from.startsWith(to)) {
			throw new CommandException(from + " overlaps the copy that would be made of it");
		}
		deleteTree(to);
		copyTree(from, to);
		Files.deleteIfExists(to.resolve("session.lock"));
		return to;
	}

	private static void copyTree(Path from, Path to) throws IOException {
		Files.walkFileTree(from, new SimpleFileVisitor<>() {
			@Override
			public FileVisitResult preVisitDirectory(Path dir, BasicFileAttributes attrs) throws IOException {
				if (dir.getFileName().toString().equals(".git")) {
					return FileVisitResult.SKIP_SUBTREE;
				}
				Files.createDirectories(to.resolve(from.relativize(dir).toString()));
				return FileVisitResult.CONTINUE;
			}

			@Override
			public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) throws IOException {
				if (attrs.isRegularFile()) {
					Files.copy(file, to.resolve(from.relativize(file).toString()), StandardCopyOption.REPLACE_EXISTING);
				}
				return FileVisitResult.CONTINUE;
			}
		});
	}

	private static void deleteTree(Path root) throws IOException {
		if (!Files.exists(root)) {
			return;
		}
		Files.walkFileTree(root, new SimpleFileVisitor<>() {
			@Override
			public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) throws IOException {
				Files.delete(file);
				return FileVisitResult.CONTINUE;
			}

			@Override
			public FileVisitResult postVisitDirectory(Path dir, IOException e) throws IOException {
				Files.delete(dir);
				return FileVisitResult.CONTINUE;
			}
		});
	}

	// --- player ------------------------------------------------------------------------------------------------

	/** The player as the client sees it. Client thread. */
	static JsonObject player(Minecraft client) {
		LocalPlayer p = client.player;
		if (p == null) {
			throw new CommandException("not in a world (run `world` first)");
		}
		JsonObject o = new JsonObject();
		o.addProperty("x", round(p.getX()));
		o.addProperty("y", round(p.getY()));
		o.addProperty("z", round(p.getZ()));
		o.addProperty("yaw", round(p.getYRot()));
		o.addProperty("pitch", round(p.getXRot()));
		o.addProperty("onGround", p.onGround());
		o.addProperty("dimension", client.level.dimension().identifier().toString());
		o.addProperty("gameMode", p.gameMode() == null ? null : p.gameMode().getName());
		o.addProperty("health", p.getHealth());
		o.addProperty("food", p.getFoodData().getFoodLevel());
		o.addProperty("level", p.experienceLevel);
		o.addProperty("lookingAt", lookingAt(client));
		Inventory inventory = p.getInventory();
		o.addProperty("selectedSlot", inventory.getSelectedSlot());
		JsonArray items = new JsonArray();
		for (int i = 0; i < inventory.getContainerSize(); i++) {
			if (!inventory.getItem(i).isEmpty()) {
				JsonObject item = item(inventory.getItem(i));
				item.addProperty("slot", i);
				items.add(item);
			}
		}
		o.add("inventory", items);
		JsonArray effects = new JsonArray();
		for (MobEffectInstance e : p.getActiveEffects()) {
			JsonObject effect = new JsonObject();
			effect.addProperty("id", e.getEffect().getRegisteredName());
			effect.addProperty("amplifier", e.getAmplifier());
			effect.addProperty("ticks", e.getDuration());
			effects.add(effect);
		}
		o.add("effects", effects);
		return o;
	}

	static JsonObject item(ItemStack stack) {
		JsonObject o = new JsonObject();
		o.addProperty("item", stack.getItem().builtInRegistryHolder().getRegisteredName());
		o.addProperty("count", stack.getCount());
		o.addProperty("name", stack.getHoverName().getString());
		return o;
	}

	private static String lookingAt(Minecraft client) {
		HitResult hit = client.hitResult;
		if (hit instanceof EntityHitResult e) {
			return "entity " + e.getEntity().typeHolder().getRegisteredName();
		}
		if (hit instanceof BlockHitResult b && b.getType() == HitResult.Type.BLOCK) {
			var pos = b.getBlockPos();
			return "block " + client.level.getBlockState(pos).typeHolder().getRegisteredName()
					+ " at " + pos.getX() + " " + pos.getY() + " " + pos.getZ() + " (" + b.getDirection().getName() + " face)";
		}
		return null;
	}

	private static double round(double v) {
		return Math.round(v * 1000) / 1000.0;
	}
}
