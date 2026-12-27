package dev.blockscraper.mod;

import java.util.ArrayDeque;
import java.util.Deque;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import org.apache.logging.log4j.Level;
import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.core.LogEvent;
import org.apache.logging.log4j.core.Logger;
import org.apache.logging.log4j.core.appender.AbstractAppender;
import org.apache.logging.log4j.core.config.Property;

/** Keeps the latest WARN and ERROR log events in memory, so an agent can ask "what broke?" without reading the log. */
final class Problems extends AbstractAppender {
	private static final int LIMIT = 500;

	record Entry(long id, boolean error, String logger, String message) {
		JsonObject json() {
			JsonObject o = new JsonObject();
			o.addProperty("level", error ? "ERROR" : "WARN");
			o.addProperty("logger", logger);
			o.addProperty("message", message);
			return o;
		}
	}

	private final Deque<Entry> entries = new ArrayDeque<>();
	private long nextId;

	private Problems() {
		super("block-scraper-problems", null, null, true, Property.EMPTY_ARRAY);
	}

	static Problems install() {
		Problems p = new Problems();
		p.start();
		((Logger) LogManager.getRootLogger()).addAppender(p);
		return p;
	}

	@Override
	public void append(LogEvent event) {
		if (!event.getLevel().isMoreSpecificThan(Level.WARN)) {
			return;
		}
		StringBuilder message = new StringBuilder(event.getMessage().getFormattedMessage());
		Throwable cause = event.getThrown();
		for (int depth = 0; cause != null && depth < 5; depth++, cause = cause.getCause()) {
			message.append("\n  caused by ").append(cause);
		}
		synchronized (entries) {
			entries.add(new Entry(nextId++, event.getLevel().isMoreSpecificThan(Level.ERROR), event.getLoggerName(), message.toString()));
			if (entries.size() > LIMIT) {
				entries.remove();
			}
		}
	}

	/** Pass to {@link #since} to get only what is logged from now on. */
	long mark() {
		synchronized (entries) {
			return nextId;
		}
	}

	JsonArray since(long mark) {
		JsonArray a = new JsonArray();
		synchronized (entries) {
			entries.stream().filter(e -> e.id() >= mark).forEach(e -> a.add(e.json()));
		}
		return a;
	}

	void clear() {
		synchronized (entries) {
			entries.clear();
		}
	}
}
