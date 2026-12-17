// Read-only source identity. JNP HIPO4 from the installed coatjava distribution.
import org.jlab.jnp.hipo4.io.HipoReader;
import org.jlab.jnp.hipo4.data.Event;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.nio.charset.StandardCharsets;

class InputInfo {
    public static void main(String[] args) throws Exception {
        int count = Integer.parseInt(args[1]);
        HipoReader r = new HipoReader();
        r.open(args[0]);
        try {
            int total = r.getEventCount();
            if(total < count) throw new IllegalArgumentException("Input too short: "+total);
            String identity = "-";
            if (count > 0) {
                var ordered = MessageDigest.getInstance("SHA-256");
                var single = MessageDigest.getInstance("SHA-256");
                var hex = HexFormat.of();
                Event e = new Event();
                for(int i=0; i<count; i++) {
                    if(!r.hasNext()) throw new IllegalStateException("Unexpected end at "+i);
                    r.nextEvent(e);
                    var b = e.getEventBuffer().duplicate();
                    b.clear().limit(e.getEventBufferSize());
                    single.update(b);
                    ordered.update(hex.formatHex(single.digest()).getBytes(StandardCharsets.US_ASCII));
                    ordered.update((byte)10);
                }
                if(r.hasNext() != (total>count)) throw new IllegalStateException("Unexpected input boundary");
                identity=hex.formatHex(ordered.digest());
            }
            System.out.println("TEST6_INPUT "+total+" "+count+" "+identity);
        } finally { r.close(); }
    }
}
