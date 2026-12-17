import groovy.json.JsonSlurper
import org.jlab.detector.pulse.ModeAHDC
import org.jlab.geom.base.ConstantProvider
import org.jlab.geom.detector.alert.AHDC.AlertDCFactory
import org.jlab.io.hipo.HipoDataEvent
import org.jlab.jnp.hipo4.data.Event
import org.jlab.jnp.hipo4.data.SchemaFactory
import org.jlab.rec.ahdc.Hit.Hit
import org.jlab.rec.ahdc.Hit.HitReader
import org.jlab.rec.alert.projections.TrackProjection
import org.jlab.rec.alert.projections.TrackProjector
import org.jlab.utils.groups.IndexedTable
import java.nio.charset.StandardCharsets
import java.security.MessageDigest

/**
 * Fresh Test6 pipeline diagnostics. The inputs are controlled fixtures and exact
 * official 14.2.0 bank dictionaries. No earlier macro, output, event mapping, fit,
 * or study result is read. Native classes remain unchanged.
 *
 * Set -Dtest6.audit.home=/path/to/pack; otherwise the current directory is used.
 * Expected dictionaries live in native_schemas/ under that directory.
 *
 * REPRODUCED is a specific counterexample, not a statement about its frequency
 * in a physics file. CONTROL_PASS is an API/calibration control, not a bug.
 */
class NativePipelineAudit {
    static final String BASE = 'https://github.com/JeffersonLab/coatjava/blob/14.2.0/'
    static final String PROJECTOR = BASE+'reconstruction/alert/src/main/java/org/jlab/rec/alert/projections/TrackProjector.java'
    static final String WAVEFORM = BASE+'common-tools/clas-detector/src/main/java/org/jlab/detector/pulse/ModeAHDC.java'
    static final Map<String,String> DICTIONARIES = [
        'alert.json':'3960509d23df39706b9822be32d66af96cd5bed0c7c6e67e90892decaca8a7ee',
        'mc.json':'7365e523896705ff15afaec42c66ce9b889ed81b6155be2d98a917c44bd47b05',
        'data.json':'ca943618b9c407033b0ddbfcc2cf420c58877ba042df3ed1544bab22b2e7a5cf',
        'event.json':'d834f3af1b6355508abe9496d3b5873367069b95f08313204883eadeb02212bb',
        'header.json':'d32eb011930e28897e3d0fa1a70255bca53a7e93071954a1dd3b5dc0b2b8b79a'
    ].asImmutable()

    static File home() {new File(System.getProperty('test6.audit.home','.')).canonicalFile}
    static String digest(byte[] bytes) {MessageDigest.getInstance('SHA-256').digest(bytes).encodeHex().toString()}
    static SchemaFactory schemas() {
        File directory = new File(home(),'native_schemas')
        Set<String> present=(directory.listFiles() ?: new File[0]).findAll {
            it.isFile() && it.name.endsWith('.json')
        }.collect {it.name} as Set<String>
        if(present!=DICTIONARIES.keySet())
            throw new IllegalStateException('The fixture schema directory must contain exactly the five pinned JSON dictionaries.')
        DICTIONARIES.each {String name,String sha ->
            File input = new File(directory,name)
            if (!input.isFile() || digest(input.bytes) != sha)
                throw new IllegalStateException('Official fixture dictionary missing or hash mismatch: '+input)
        }
        SchemaFactory factory = new SchemaFactory()
        factory.initFromDirectory(directory.absolutePath)
        factory
    }
    static HipoDataEvent emptyEvent(SchemaFactory factory) {new HipoDataEvent(new Event(),factory)}

    static Map check(String id,String title,List<String> source,String scope,Closure body) {
        Map result=[id:id,title:title,source:source,scope:scope,kind:'COUNTEREXAMPLE']
        try {
            Map values=body.call()
            boolean reproduced=(boolean)values.remove('reproduced')
            result.putAll(values)
            result.status=reproduced?'REPRODUCED':'NOT_REPRODUCED'
        } catch(Throwable failure) {
            result.status='TEST_ERROR'
            result.expected='The native diagnostic completes.'
            result.observed=[error:failure.toString()]
        }
        result
    }
    static Map control(String id,String title,List<String> source,Closure body) {
        Map result=[id:id,title:title,source:source,
            scope:'Controlled native API fixture; no claim about event-file prevalence.',kind:'CONTROL']
        try {
            Map values=body.call()
            boolean pass=(boolean)values.remove('passed')
            result.putAll(values)
            result.status=pass?'CONTROL_PASS':'CONTROL_FAIL'
        } catch(Throwable failure) {
            result.status='TEST_ERROR'
            result.expected='The native diagnostic completes.'
            result.observed=[error:failure.toString()]
        }
        result
    }

    static HipoDataEvent trackEvent(SchemaFactory factory,List<Map> tracks) {
        HipoDataEvent event=emptyEvent(factory)
        def bank=event.createBank('AHDC::track',tracks.size())
        tracks.eachWithIndex {Map row,int index ->
            bank.setInt('trackid',index,(int)row.id)
            ['x','y','z','px','py','pz'].each {String key ->bank.setFloat(key,index,((Number)row[key]).floatValue())}
        }
        event.appendBank(bank)
        event
    }
    static List<Double> barPoint(TrackProjection projection) {
        [projection.getBarIntersect().x(),projection.getBarIntersect().y(),projection.getBarIntersect().z()]
    }
    static boolean finite(List values) {values.every {it instanceof Number && Double.isFinite(((Number)it).doubleValue())}}
    static double separation(List a,List b) {
        Math.sqrt((0..<a.size()).collect {int index ->Math.pow(a[index]-b[index],2)}.sum() as double)
    }

    static Map captureNative(Closure call) {
        PrintStream originalOut=System.out, originalErr=System.err
        ByteArrayOutputStream out=new ByteArrayOutputStream(),err=new ByteArrayOutputStream()
        Object value
        try {
            System.setOut(new PrintStream(out,true,StandardCharsets.UTF_8))
            System.setErr(new PrintStream(err,true,StandardCharsets.UTF_8))
            value=call.call()
        } finally {
            System.out.flush();System.err.flush()
            System.setOut(originalOut);System.setErr(originalErr)
        }
        [value:value,stdout:out.toString(StandardCharsets.UTF_8),stderr:err.toString(StandardCharsets.UTF_8)]
    }

    static short[] ordinaryWaveform(int offset=0) {
        int[] values=[300,300,300,300,320,400,600,900,1200,1500,1500,1400,
                      1200,1000,800,600,500,400,340,310,300,300,300,300,300,300,300,300,300,300] as int[]
        short[] samples=new short[values.length]
        for(int index=0;index<values.length;index++) samples[index]=(short)(values[index]+offset)
        samples
    }
    static short[] finalIntervalWaveform(boolean earlierCrossing=false) {
        short[] samples=[300,300,300,300,300,300,300,300,350,400,2000,1900,
                         1850,1800,1750,1700,1650,1600,1550,1500,1450,1400,1300,1100,
                         900,700,500,350,300,300] as short[]
        if(earlierCrossing) samples[9]=(short)1400
        samples
    }
    static IndexedTable table(Map<String,Double> values) {
        IndexedTable t=new IndexedTable(3,values.keySet().collect {it+'/D'}.join(':'))
        t.addEntry(1,11,1)
        values.each {String key,Double value ->t.setDoubleValue(value,key,1,11,1)}
        t
    }

    static List<Map> run() {
        List<Map> results=[]
        SchemaFactory factory
        try {factory=schemas()} catch(Throwable failure) {
            return [[id:'PIPELINE_DICTIONARY_PREFLIGHT',title:'Official fixture dictionaries',kind:'CONTROL',
                status:'TEST_ERROR',expected:'All five exact official 14.2.0 dictionaries pass SHA-256.',
                observed:[error:failure.toString()],scope:'No pipeline fixture was executed.',
                source:[BASE+'etc/bankdefs/hipo4/']]]
        }

        Map first=[id:7,x:0d,y:0d,z:5d,px:420d,py:25d,pz:180d]
        Map second=[id:19,x:0d,y:0d,z:28d,px:30d,py:410d,pz:120d]

        results << check('PIPE_PROJECTION_ALIAS','Separate tracks share the same mutable projection object',
            [PROJECTOR+'#L108-L138'],
            'Conventional ALERT::projections only. This object is not the Kalman ATOF surface state.',{
                TrackProjector isolatedFirst=new TrackProjector()
                isolatedFirst.projectTracks(trackEvent(factory,[first]))
                List<Double> referenceFirst=barPoint(isolatedFirst.getProjections().get(0))
                TrackProjector isolatedSecond=new TrackProjector()
                isolatedSecond.projectTracks(trackEvent(factory,[second]))
                List<Double> referenceSecond=barPoint(isolatedSecond.getProjections().get(0))
                TrackProjector combined=new TrackProjector()
                combined.projectTracks(trackEvent(factory,[first,second]))
                def projections=combined.getProjections()
                boolean shared=projections.get(0).is(projections.get(1))
                List<Double> observedFirst=barPoint(projections.get(0))
                List<Double> observedSecond=barPoint(projections.get(1))
                [reproduced:shared && finite(referenceFirst+referenceSecond+observedFirst+observedSecond)
                    && separation(referenceFirst,referenceSecond)>1d
                    && separation(observedFirst,referenceSecond)<1e-10d
                    && separation(observedSecond,referenceSecond)<1e-10d,
                 expected:[distinct_objects:true,first_alone_bar_mm:referenceFirst,second_alone_bar_mm:referenceSecond],
                 observed:[same_object:shared,combined_first_bar_mm:observedFirst,combined_second_bar_mm:observedSecond],
                 interpretation:'Allocating once before the loop overwrites the first projection when the second track is processed.']
            })

        results << check('PIPE_PROJECTION_TRACK_ID','Conventional projection ignores the banked track ID',
            [PROJECTOR+'#L108-L136',BASE+'etc/bankdefs/hipo4/alert.json'],
            'Conventional ALERT::projections association; no claim that this changes the separate AI match or Kalman fit.',{
                TrackProjector projector=new TrackProjector()
                HipoDataEvent event=trackEvent(factory,[first])
                projector.projectTracks(event)
                int actual=projector.getProjections().get(0).getTrackID()
                int inputId=event.getBank('AHDC::track').getInt('trackid',0)
                TrackProjection controlProjection=new TrackProjection()
                controlProjection.setTrackID(7)
                int controlId=controlProjection.getTrackID()
                [reproduced:inputId==7 && actual!=7 && controlId==7,
                 expected:[input_track_id:7,projection_track_id:7],
                 observed:[native_input_bank_track_id:inputId,native_projection_track_id:actual,
                           projection_direct_set_get_control_track_id:controlId],
                 interpretation:'The projector uses the number of tracks plus one. Native input-bank access and projection ID storage preserve 7 in the controls.']
            })

        results << check('PIPE_MC_ID_FIELD','MC projector requests a field absent from the official MC bank',
            [PROJECTOR+'#L148-L172',BASE+'etc/bankdefs/hipo4/mc.json'],
            'Simulation-only projectMCTracks API. ALERTEngine calls projectTracks, not this method.',{
                HipoDataEvent event=emptyEvent(factory)
                def bank=event.createBank('MC::Particle',1)
                bank.setInt('pid',0,2212)
                [vx:0f,vy:0f,vz:3f,px:0.45f,py:0.02f,pz:0.15f,vt:0f].each {String key,Float value ->bank.setFloat(key,0,value)}
                event.appendBank(bank)
                def dictionary=new JsonSlurper().parse(new File(home(),'native_schemas/mc.json'))
                List<String> fields=dictionary.find {it.name=='MC::Particle'}.entries.collect {it.name}
                TrackProjector projector=new TrackProjector()
                Map captured=captureNative {projector.projectMCTracks(event)}
                String diagnostic=captured.stdout+captured.stderr
                List<Integer> ids=projector.getProjections().collect {it.getTrackID()}
                [reproduced:!fields.contains('id') && diagnostic.contains('entry id') && ids.size()==1,
                 expected:'Only request fields that exist in MC::Particle, and define a supported track-identity policy.',
                 observed:[official_fields:fields,native_diagnostic:diagnostic.trim(),returned_projection_ids:ids],
                 interpretation:'pid is a particle species code, not a substitute row identity. This test does not prescribe a new ID convention.']
            })

        results << check('PIPE_WAVEFORM_BASELINE','Waveform pedestal average includes an extra minus99',
            [WAVEFORM+'#L86-L105'],
            'AHDC waveform extraction when AHDC::wf is present; absent waveform banks do not call this extraction.',{
                short[] samples=ordinaryWaveform()
                def pulse=new ModeAHDC().extract(null,37,0L,0L,samples).get(0)
                def shifted=new ModeAHDC().extract(null,38,0L,0L,ordinaryWaveform(100)).get(0)
                double nativePedestal=pulse.pedestal, shiftedPedestal=shifted.pedestal
                [reproduced:Math.abs(nativePedestal-275.25d)<1e-6d && Math.abs(shiftedPedestal-375.25d)<1e-6d,
                 expected:[first_four_samples:[300,300,300,300],arithmetic_mean:300d,
                           shifted_first_four_samples:[400,400,400,400],shifted_arithmetic_mean:400d],
                 observed:[native_pedestal:nativePedestal,shifted_native_pedestal:shiftedPedestal,
                           pedestal_bias:nativePedestal-300d],
                 interpretation:'The native accumulator starts at -99 instead of 0 before four samples are added and averaged.']
            })

        results << check('PIPE_WAVEFORM_FINAL_RISE','Leading-edge search misses the final interval before the peak',
            [WAVEFORM+'#L255-L291',WAVEFORM+'#L399-L447'],
            'AHDC waveform extraction for pulses whose first half-amplitude crossing is immediately before the peak.',{
                short[] samples=finalIntervalWaveform(false)
                def pulse=new ModeAHDC().extract(null,61,0L,0L,samples).get(0)
                short[] controlSamples=finalIntervalWaveform(true)
                def earlier=new ModeAHDC().extract(null,62,0L,0L,controlSamples).get(0)
                double threshold=0.5d*pulse.adcMax
                boolean crossing=samples[9]<threshold && samples[10]>=threshold
                // Expected location follows the documented native linear-interpolation definition,
                // using its own returned amplitude and already baseline-subtracted samples.
                // The native timestamp0 correction is +4ns (0.5 *8).
                double interpolation=4d+48d*(9d+(threshold-samples[9])/(samples[10]-samples[9]))
                boolean anyEarlierCrossing=false
                for(int i=0;i<9;i++) anyEarlierCrossing|=samples[i]<threshold && samples[i+1]>=threshold
                [reproduced:crossing && !anyEarlierCrossing && pulse.wftype==5 && pulse.leadingEdgeTime==4f
                    && earlier.wftype<=2 && earlier.leadingEdgeTime>4f,
                 expected:[valid_last_interval_ns:[436d,484d],linear_interpolation_from_native_samples_ns:interpolation],
                 observed:[native_leading_edge_ns:pulse.leadingEdgeTime,native_wf_type:pulse.wftype,
                           native_threshold:threshold,baseline_subtracted_bin9:samples[9],baseline_subtracted_bin10:samples[10],
                           earlier_crossing_control_leading_edge_ns:earlier.leadingEdgeTime,
                           earlier_crossing_control_wf_type:earlier.wftype],
                 interpretation:'The loop ends at bin < binMax-1, omitting the segment from binMax-1 to binMax. The earlier-crossing control succeeds.']
            })

        results << control('PIPE_HIT_CALIBRATION_CONTROL','Native raw-hit timing, gain, ToT, and wire-bank round trip',
            [BASE+'reconstruction/alert/src/main/java/org/jlab/rec/ahdc/Hit/HitReader.java#L111-L187',
             BASE+'reconstruction/alert/src/main/java/org/jlab/rec/ahdc/Banks/RecoBankWriter.java#L18-L37'],{
                ConstantProvider alignment=[
                    hasConstant:{String key->key.startsWith('/geometry/alert/ahdc/')},
                    length:{String key->key.contains('wire_alignment')?576:8},
                    getInteger:{String key,int index->0},getDouble:{String key,int index->0d}
                ] as ConstantProvider
                def geometry=new AlertDCFactory().createDetectorCLAS(alignment)
                HipoDataEvent event=emptyEvent(factory)
                def adc=event.createBank('AHDC::adc',1)
                adc.setByte('sector',0,(byte)1);adc.setByte('layer',0,(byte)11)
                adc.setShort('component',0,(short)1);adc.setByte('order',0,(byte)0)
                adc.setInt('ADC',0,1000);adc.setFloat('leadingEdgeTime',0,50f)
                adc.setFloat('timeOverThreshold',0,100f);adc.setFloat('ped',0,300f)
                adc.setShort('wfType',0,(short)0)
                def rec=event.createBank('REC::Event',1);rec.setFloat('startTime',0,3f)
                event.appendBanks(adc,rec)
                IndexedTable cuts=table([t_min:-100d,t_max:1000d,tot_min:0d,tot_max:1000d,
                                         adc_min:0d,adc_max:10000d,ped_min:0d,ped_max:1000d])
                IndexedTable t0=table([t0:10d]),tot=table([totCorr:2d])
                IndexedTable t2d=table([p1_int:0d,p1_slope:0.02d,p2_int:0d,p2_slope:0.02d,
                    p3_int:0d,p3_slope:0.02d,t1_x0:100d,t1_width:10d,t2_x0:200d,t2_width:10d,
                    z0:0d,z1:0d,z2:0d,extra1:0d,extra2:0d,chi2ndf:0d])
                Hit hit=new HitReader(event,geometry,false,cuts,t0,t2d,tot,table([gainCorr:1.2d])).get_AHDCHits().get(0)
                hit.setTrackId(7);hit.setResidual(-0.25d);hit.setResidual_LR(0.125d)
                def written=new org.jlab.rec.ahdc.Banks.RecoBankWriter().fillAHDCHitsBank(event,new ArrayList<Hit>([hit]))
                event.appendBank(written)
                def readback=event.getBank('AHDC::hits')
                Hit zeroGain=new HitReader(event,geometry,false,cuts,t0,t2d,tot,table([gainCorr:0d])).get_AHDCHits().get(0)
                Map actual=[calibrated_time:hit.getTime(),raw_adc:hit.getRawADC(),calibrated_adc:hit.getADC(),
                    calibrated_tot:hit.getToT(),source_row_id:hit.getId(),zero_gain_adc:zeroGain.getADC(),
                    stored_id:readback.getShort('id',0),stored_trackid:readback.getInt('trackid',0),
                    stored_adc:readback.getInt('adc',0),stored_time:readback.getDouble('time',0),
                    stored_residual:readback.getDouble('residual',0),stored_residual_lr:readback.getDouble('residual_LR',0)]
                Map expected=[calibrated_time:37d,raw_adc:1000d,calibrated_adc:1200d,calibrated_tot:200d,
                    source_row_id:1,zero_gain_adc:1000d,stored_id:1,stored_trackid:7,stored_adc:1200,
                    stored_time:37d,stored_residual:-0.25d,stored_residual_lr:0.125d]
                [passed:actual==expected,expected:expected,observed:actual,
                 interpretation:'Native HitReader treats gain0 as no gain correction. This control does not test the separate engine division by gain.']
            })
        results
    }
}
