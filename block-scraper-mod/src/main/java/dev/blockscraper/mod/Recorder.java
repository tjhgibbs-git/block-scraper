package dev.blockscraper.mod;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayDeque;
import java.util.Deque;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import com.google.gson.JsonObject;
import com.mojang.blaze3d.platform.NativeImage;
import com.mojang.blaze3d.systems.RenderSystem;

import net.minecraft.client.DeltaTracker;
import net.minecraft.client.Minecraft;
import net.minecraft.client.Screenshot;
import net.minecraft.client.gui.GuiGraphicsExtractor;

import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.screen.v1.ScreenEvents;

import dev.blockscraper.core.CommandException;

/**
 * Records video frames in game time: while recording, every tick the session runs adds {@code fps / 20} frames (or one
 * every {@code 20 / fps} ticks), so the video plays at real speed however slow rendering is.
 *
 * <p>Fabric's {@code takeScreenshot} ticks the game until the GPU has handed the pixels back, which would skip game time
 * between frames. This renders the same way but doesn't wait: the readback finishes during later ticks, and PNGs are
 * written on worker threads.
 */
final class Recorder {
	static final int TICKS_PER_SECOND = 20;
	private static final int MAX_IN_FLIGHT = 12;
	private static final int RING_TICKS = 8;

	private final ClientGameTestContext context;
	private Session session;

	private record Session(Path dir, int framesPerTick, int ticksPerFrame, int fps, boolean cursor, ExecutorService writer,
			Deque<CompletableFuture<Path>> inFlight, int[] counters) {
		static final int FRAMES = 0;
		static final int TICKS = 1;
	}

	// Last click, in GUI coordinates, for the overlay. Safe unsynchronised: Fabric runs only one of the client and
	// gametest threads at a time.
	private double clickX;
	private double clickY;
	private int clickAge = RING_TICKS;

	Recorder(ClientGameTestContext context) {
		this.context = context;
		// Screens get fresh event objects on every init, so this adds exactly one listener each time.
		ScreenEvents.AFTER_INIT.register((client, screen, width, height) ->
				ScreenEvents.afterExtract(screen).register((s, graphics) -> drawCursor(client, graphics)));
	}

	boolean active() {
		return session != null;
	}

	JsonObject start(Path dir, int fps, boolean cursor) throws IOException {
		if (session != null) {
			throw new CommandException("already recording into " + session.dir());
		}
		if (fps < 1 || fps > 120 || (fps % TICKS_PER_SECOND != 0 && TICKS_PER_SECOND % fps != 0)) {
			throw new CommandException("fps must divide 20 or be a multiple of it (5, 10, 20, 40, 60): the game runs at 20 ticks a second");
		}
		Files.createDirectories(dir);
		session = new Session(dir, Math.max(1, fps / TICKS_PER_SECOND), Math.max(1, TICKS_PER_SECOND / fps), fps, cursor,
				Executors.newFixedThreadPool(2, r -> {
					Thread t = new Thread(r, "block-scraper frame writer");
					t.setDaemon(true);
					return t;
				}), new ArrayDeque<>(), new int[2]);
		clickAge = RING_TICKS;
		try {
			frame(1); // the state the video starts from
		} catch (RuntimeException e) {
			abandon();
			throw e;
		}
		return describe();
	}

	JsonObject stop() {
		if (session == null) {
			throw new CommandException("not recording");
		}
		try {
			while (!session.inFlight().isEmpty()) {
				awaitOldest();
			}
			return describe();
		} finally {
			abandon();
		}
	}

	/** Drops the session without waiting for pending frames. */
	void abandon() {
		if (session != null) {
			session.writer().shutdown();
			session = null;
		}
	}

	JsonObject describe() {
		JsonObject o = new JsonObject();
		if (session != null) {
			o.addProperty("frames", session.counters()[Session.FRAMES]);
			o.addProperty("ticks", session.counters()[Session.TICKS]);
			o.addProperty("fps", session.fps());
			o.addProperty("dir", session.dir().toString());
		}
		return o;
	}

	/** Advances the game, recording the ticks if a recording is running. */
	void tick(int ticks) {
		for (int i = 0; i < ticks; i++) {
			context.waitTick();
			if (session == null) {
				continue;
			}
			clickAge++;
			int tick = ++session.counters()[Session.TICKS];
			if (tick % session.ticksPerFrame() == 0) {
				for (int f = 1; f <= session.framesPerTick(); f++) {
					frame((float) f / session.framesPerTick());
				}
			}
		}
	}

	void clicked(double x, double y) {
		clickX = x;
		clickY = y;
		clickAge = 0;
	}

	/** Shot during a recording: the ticks it waits for the GPU are recorded like any others. */
	void shot(Path out) {
		CompletableFuture<Path> pending = capture(out, 1, session.writer());
		while (!pending.isDone()) {
			tick(1);
		}
		join(pending);
	}

	private void frame(float partialTick) {
		Session s = session;
		Path file = s.dir().resolve(String.format("%06d.png", s.counters()[Session.FRAMES]++));
		s.inFlight().add(capture(file, partialTick, s.writer()));
		while (s.inFlight().size() > MAX_IN_FLIGHT) {
			awaitOldest();
		}
	}

	private void awaitOldest() {
		CompletableFuture<Path> oldest = session.inFlight().peek();
		// Readbacks are delivered by the render thread, so give it frames without letting game time pass.
		for (int i = 0; !oldest.isDone(); i++) {
			if (i > 6000) {
				throw new CommandException("the GPU never returned a recorded frame");
			}
			context.runOnClient(client -> {
				RenderSystem.getDevice().createCommandEncoder().submit();
				RenderSystem.executePendingTasks();
			});
			try {
				Thread.sleep(2);
			} catch (InterruptedException e) {
				Thread.currentThread().interrupt();
				throw new CommandException("interrupted while recording");
			}
		}
		session.inFlight().remove();
		join(oldest);
	}

	private static void join(CompletableFuture<Path> f) {
		try {
			f.join();
		} catch (CompletionException e) {
			throw new CommandException("could not save a frame: " + e.getCause(), e.getCause());
		}
	}

	private CompletableFuture<Path> capture(Path out, float partialTick, ExecutorService writer) {
		CompletableFuture<Path> done = new CompletableFuture<>();
		context.runOnClient(client -> {
			client.gui.toastManager().clear();
			DeltaTracker delta = new FixedDelta(partialTick);
			client.gameRenderer.update(delta);
			client.gameRenderer.extract(delta, true);
			client.gameRenderer.render();
			RenderSystem.getDevice().createCommandEncoder().submit();
			Screenshot.takeScreenshot(client.gameRenderer.mainRenderTarget(), image -> writer.execute(() -> {
				try (NativeImage i = image) {
					i.writeToFile(out);
					done.complete(out);
				} catch (Throwable t) {
					done.completeExceptionally(t);
				}
			}));
		});
		return done;
	}

	private record FixedDelta(float partialTick) implements DeltaTracker {
		@Override
		public float getGameTimeDeltaTicks() {
			return partialTick;
		}

		@Override
		public float getGameTimeDeltaPartialTick(boolean ignoreFrozenGame) {
			return partialTick;
		}

		@Override
		public float getRealtimeDeltaTicks() {
			return partialTick;
		}
	}

	// --- cursor overlay: the framebuffer never contains the system cursor -----------------------------------------

	private static final int CURSOR_ROWS = 11;

	private void drawCursor(Minecraft client, GuiGraphicsExtractor g) {
		if (session == null || !session.cursor()) {
			return;
		}
		g.nextStratum(); // above the screen's own widgets
		if (clickAge < RING_TICKS) {
			int r = 7 + clickAge;
			int colour = 0xFF - clickAge * 0xC0 / RING_TICKS << 24 | 0xFF4F00;
			int x = (int) clickX;
			int y = (int) clickY;
			g.outline(x - r, y - r, 2 * r + 1, 2 * r + 1, colour);
			g.outline(x - r + 1, y - r + 1, 2 * r - 1, 2 * r - 1, colour);
		}
		int x = (int) client.mouseHandler.getScaledXPos(client.getWindow());
		int y = (int) client.mouseHandler.getScaledYPos(client.getWindow());
		for (int row = 0; row < CURSOR_ROWS; row++) {
			int w = row < 8 ? row + 1 : Math.max(1, 11 - row); // a plain arrow: widening, then the short tail
			g.fill(x - 1, y + row - 1, x + w + 1, y + row + 2, 0xFF000000);
		}
		for (int row = 0; row < CURSOR_ROWS; row++) {
			int w = row < 8 ? row + 1 : Math.max(1, 11 - row);
			g.fill(x, y + row, x + w, y + row + 1, 0xFFFFFFFF);
		}
	}
}
