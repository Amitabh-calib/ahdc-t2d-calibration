/* Read-only class-origin guard for one unchanged iterative Groovy stage.
 * Usage: CheckedGroovyStage.groovy CLASS_SPEC.json SPEC_SHA256 TARGET.groovy [args...]
 * No detector engine or fitter is instantiated by the guard. A failed check
 * stops before the target script is evaluated; target failures remain failures.
 */
import groovy.json.JsonSlurper
import java.security.MessageDigest

class Test6CheckedStage {
    static void need(boolean condition, String message) {
        if (!condition) throw new IllegalStateException(message)
    }

    static String hash(byte[] data) {
        MessageDigest.getInstance('SHA-256').digest(data).encodeHex().toString()
    }

    static int verify(File specification, String expectedDigest, ClassLoader loader) {
        need(specification.isFile(), 'Class-origin specification missing: ' + specification)
        byte[] bytes = specification.bytes
        need(expectedDigest ==~ /[0-9a-f]{64}/, 'Invalid required class-origin specification digest')
        need(hash(bytes) == expectedDigest, 'Class-origin specification changed: ' + specification)
        def parsed = new JsonSlurper().parse(bytes, 'UTF-8')
        need(parsed instanceof Map && !parsed.isEmpty(), 'Empty or invalid class-origin specification')
        Map spec = (Map) parsed
        spec.each { nameValue, expectedValue ->
            need(nameValue instanceof String && expectedValue instanceof Map,
                 'Invalid class-origin specification entry')
            String name = (String) nameValue
            Map expected = (Map) expectedValue
            need(expected.sha256 instanceof String && expected.origin instanceof String,
                 'Incomplete class-origin entry: ' + name)
            Class loaded = Class.forName(name, false, loader)
            need(loaded.protectionDomain?.codeSource?.location != null,
                 'Loaded class has no code origin: ' + name)
            String resource = '/' + name.replace('.', '/') + '.class'
            InputStream input = loaded.getResourceAsStream(resource)
            need(input != null, 'Loaded class bytes unavailable: ' + name)
            byte[] actualBytes = input.withCloseable { it.readAllBytes() }
            need(hash(actualBytes) == expected.sha256, 'Loaded class bytes differ: ' + name)
            File actualOrigin = new File(loaded.protectionDomain.codeSource.location.toURI()).canonicalFile
            File expectedOrigin = new File(new URI(expected.origin as String)).canonicalFile
            need(actualOrigin == expectedOrigin,
                 'Loaded class origin differs: ' + name + '; actual=' + actualOrigin + '; expected=' + expectedOrigin)
        }
        return spec.size()
    }
}

if (args.length < 3) throw new IllegalArgumentException(
        'Usage: CheckedGroovyStage.groovy CLASS_SPEC.json SPEC_SHA256 TARGET.groovy [args...]')
File specification = new File(args[0]).canonicalFile
String expectedDigest = args[1]
File target = new File(args[2]).canonicalFile
Test6CheckedStage.need(target.isFile(), 'Target Groovy stage is missing: ' + target)
ClassLoader verifiedLoader = Test6CheckedStage.class.classLoader
int count = Test6CheckedStage.verify(specification, expectedDigest, verifiedLoader)
println('CLASS ORIGIN CHECK PASS | classes=' + count + ' | specification_sha256=' + expectedDigest
        + ' | specification=' + specification + ' | target=' + target.name)
System.out.flush()
String[] forwarded = Arrays.copyOfRange((String[]) args, 3, args.length)
Binding stageBinding = new Binding()
stageBinding.setVariable('args', forwarded)
new GroovyShell(verifiedLoader, stageBinding).evaluate(target)
