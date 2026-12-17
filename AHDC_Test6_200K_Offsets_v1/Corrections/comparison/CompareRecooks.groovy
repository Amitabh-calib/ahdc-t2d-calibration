/* Fresh, streaming comparison of two independently recooked, ordered HIPO
 * files. Uses the unchanged official HIPO4 reader and schema/bank APIs.
 * This is descriptive accounting; no new fit or reconstruction is performed.
 */
import groovy.json.JsonOutput
import groovy.transform.CompileStatic
import org.jlab.jnp.hipo4.data.Bank
import org.jlab.jnp.hipo4.data.Event
import org.jlab.jnp.hipo4.data.Schema
import org.jlab.jnp.hipo4.io.HipoReader
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.util.zip.GZIPOutputStream

@CompileStatic
class FiniteMoments {
    long seen=0, finite=0, zeros=0, nan=0, positiveInfinity=0, negativeInfinity=0, underflow=0, overflow=0
    double scale=0.0d, meanScaled=0.0d, m2Scaled=0.0d, squareScaled=0.0d
    double min=Double.POSITIVE_INFINITY, max=Double.NEGATIVE_INFINITY
    long[] bins=new long[400]
    void add(double x) {
        seen++
        if(!Double.isFinite(x)) {
            if(Double.isNaN(x))nan++
            else if(x>0)positiveInfinity++
            else negativeInfinity++
            return
        }
        finite++
        if(x==0.0d)zeros++
        min=Math.min(min,x);max=Math.max(max,x)
        // Welford moments in units of the largest observed absolute value.
        // Scaling keeps finite outliers in the global statistics without
        // overflowing x*x; it is not a cut, clipping, or reweighting.
        double magnitude=Math.abs(x)
        if(magnitude>scale) {
            double ratio=scale==0.0d?0.0d:scale/magnitude
            meanScaled*=ratio;m2Scaled*=ratio*ratio;squareScaled*=ratio*ratio;scale=magnitude
        }
        double value=scale==0.0d?0.0d:x/scale
        double delta=value-meanScaled
        meanScaled+=delta/(double)finite
        m2Scaled+=delta*(value-meanScaled)
        squareScaled+=value*value
        if(x< -10.0d)underflow++
        else if(x>=10.0d)overflow++
        else {
            int bin=(int)Math.floor((x+10.0d)/0.05d)
            // A last-bit division roundoff immediately below the right edge
            // belongs to the last bin; actual x>=10 was handled above.
            bins[Math.min(399,Math.max(0,bin))]++
        }
    }
    static Object numberOrNull(double x){Double.isFinite(x)?(Object)x:null}
    Map report() {
        double mean=meanScaled*scale
        double rms=finite>0?Math.sqrt(Math.max(0.0d,squareScaled/(double)finite))*scale:Double.NaN
        double sd=finite>0?Math.sqrt(Math.max(0.0d,m2Scaled/(double)finite))*scale:Double.NaN
        double sampleSd=finite>1?Math.sqrt(Math.max(0.0d,m2Scaled/(double)(finite-1)))*scale:Double.NaN
        return [seen:seen,finite:finite,finite_zero:zeros,finite_nonzero:finite-zeros,
            nan:nan,positive_infinity:positiveInfinity,negative_infinity:negativeInfinity,
            mean:finite>0?numberOrNull(mean):null,rms:finite>0?numberOrNull(rms):null,
            population_stddev:finite>0?numberOrNull(sd):null,sample_stddev:finite>1?numberOrNull(sampleSd):null,
            minimum:finite>0?min:null,maximum:finite>0?max:null,
            numerical_moment_overflow:finite>0&&(!Double.isFinite(mean)||!Double.isFinite(rms)||!Double.isFinite(sd)||(finite>1&&!Double.isFinite(sampleSd))),
            histogram_underflow:underflow,histogram_overflow:overflow,histogram_counts:bins.toList()]
    }
}

@CompileStatic
class FloatCellCounts {
    long rows=0, finiteZero=0, finiteNonzero=0, nan=0, positiveInfinity=0, negativeInfinity=0
    void add(double x) {
        rows++
        if(Double.isFinite(x)){if(x==0.0d)finiteZero++;else finiteNonzero++}
        else if(Double.isNaN(x))nan++
        else if(x>0)positiveInfinity++
        else negativeInfinity++
    }
    Map report(){[rows:rows,finite_zero:finiteZero,finite_nonzero:finiteNonzero,nan:nan,positive_infinity:positiveInfinity,negative_infinity:negativeInfinity]}
}

class RecookPairComparison {
    static final List<String> STATE=['x','y','z','px','py','pz']
    static final List<String> RESIDUALS=['residual','residual_LR']
    static final List<String> LAYERS=['SL1/L1','SL2/L1','SL2/L2','SL3/L1','SL3/L2','SL4/L1','SL4/L2','SL5/L1']
    static final Set<String> RAW=['AHDC::adc','AHDC::wf','AHDC::tdc','ATOF::adc','ATOF::wf','ATOF::tdc'] as Set
    static void require(boolean condition,String message){if(!condition)throw new IllegalStateException(message)}
    static void increment(Map counts,String key,long n=1L){counts[key]=((Number)(counts[key]?:0L)).longValue()+n}
    static Number number(Bank b,String name,int row) {
        switch(b.schema.getType(name)) {
            case 1:return b.getByte(name,row)
            case 2:return b.getShort(name,row)
            case 3:return b.getInt(name,row)
            case 4:return b.getFloat(name,row)
            case 5:return b.getDouble(name,row)
            case 8:return b.getLong(name,row)
            default:throw new IllegalStateException('Unsupported numeric field '+b.schema.name+'.'+name)
        }
    }
    static String text(Object value){value==null?'':value.toString().replace('\t',' ').replace('\n',' ').replace('\r',' ')}
    static void row(Writer out,List values){out.write(values.collect{text(it)}.join('\t'));out.write('\n')}
    static void writeJson(File path,Map data){path.setText(JsonOutput.prettyPrint(JsonOutput.toJson(data))+'\n','UTF-8')}
    static Map schemaShape(Schema schema) {
        [name:schema.name,group:schema.group,item:schema.item,
         fields:(0..<schema.elements).collect{int i->String n=schema.getElementName(i);[name:n,type:schema.getType(n)]}]
    }
    static boolean selected(String name){(name.startsWith('AHDC::')||name.startsWith('ATOF::')||name.startsWith('ALERT::'))&&!RAW.contains(name)}
    static Map emptyMoments(List<String> scopes) {
        Map moments=[:]
        for(String scope:scopes)for(String field:RESIDUALS)for(String layer:['ALL']+LAYERS)moments[scope+'/'+field+'/'+layer]=new FiniteMoments()
        moments
    }
    static Map initializeArm(HipoReader reader,String label) {
        Map arm=[label:label,definitions:[:],banks:[:],fields:[:],track:[:],associations:[:],moments:[:],events:0L,nonfinite_cells:0L,events_with_nonfinite_cells:0L]
        arm.moments=emptyMoments(['all_hit_rows','associated_unique_finite_kf'])
        for(String association:['unassociated_negative_id','no_kf_row_for_id','ambiguous_kf_id','nonfinite_kf','finite_kf'])arm.associations[association]=0L
        List<Schema> schemas=reader.schemaFactory.schemaList.findAll{selected(it.name)}.sort{it.name}
        for(Schema s:schemas) {
            List<String> floats=(0..<s.elements).collect{s.getElementName(it)}.findAll{s.getType(it) in [4,5]}
            arm.definitions[s.name]=[bank:new Bank(s),floats:floats,schema:schemaShape(s)]
            arm.banks[s.name]=[events_present:0L,rows:0L,rows_with_nonfinite_float:0L]
            for(String field:floats)arm.fields[s.name+'.'+field]=new FloatCellCounts()
        }
        for(String name:['AHDC::track','AHDC::kftrack'])arm.track[name]=[
            rows:0L,events_present:0L,rows_with_any_nonfinite_state:0L,rows_with_all_six_nonfinite_state:0L,
            rows_with_finite_state:0L,rows_with_nonfinite_chi2:0L,rows_with_finite_state_and_chi2:0L,
            rows_with_finite_state_and_nonfinite_chi2:0L,rows_with_path_zero:0L,rows_with_nonfinite_path:0L,
            duplicate_track_id_rows:0L,events_with_duplicate_track_ids:0L]
        for(String bank:['AHDC::hits','AHDC::track','AHDC::kftrack'])require(arm.definitions.containsKey(bank),'Required dictionary bank missing in '+label+': '+bank)
        for(String bank:['AHDC::track','AHDC::kftrack']) {
            Schema s=arm.definitions[bank].bank.schema
            for(String f:STATE+['trackid','chi2','path'])require(s.hasEntry(f),'Required field missing '+label+' '+bank+'.'+f)
        }
        Schema hs=arm.definitions['AHDC::hits'].bank.schema
        for(String f:['id','superlayer','layer','wire','trackid']+RESIDUALS)require(hs.hasEntry(f),'Required hit field missing: '+f)
        arm
    }
    static void addMoment(Map moments,String scope,String field,String layer,double value) {
        for(String key:[scope+'/'+field+'/ALL',scope+'/'+field+'/'+layer]) {
            if(!moments.containsKey(key))moments[key]=new FiniteMoments()
            ((FiniteMoments)moments[key]).add(value)
        }
    }
    static Map processArm(Map arm,Event event,long ordinal,List<Map> examples) {
        Map<String,Bank> present=[:]
        long nf=0L
        for(Map.Entry definitionEntry:arm.definitions.entrySet()) {
            String name=definitionEntry.key
            Map definition=definitionEntry.value
            Bank bank=definition.bank
            bank.reset()
            if(!event.hasBank(bank.schema))continue
            event.read(bank);present[name]=bank
            Map bs=arm.banks[name];bs.events_present++;bs.rows+=bank.rows
            for(int r=0;r<bank.rows;r++) {
                boolean bad=false
                for(String field:definition.floats) {
                    double value=number(bank,field,r).doubleValue()
                    ((FloatCellCounts)arm.fields[name+'.'+field]).add(value)
                    if(!Double.isFinite(value)) {
                        nf++;bad=true
                        if(examples.size()<100)examples.add([ordinal_0based:ordinal,arm:arm.label,kind:'nonfinite_cell',bank:name,row:r,field:field,value:Double.toString(value)])
                    }
                }
                if(bad)bs.rows_with_nonfinite_float++
            }
        }
        arm.events++;arm.nonfinite_cells+=nf
        if(nf>0)arm.events_with_nonfinite_cells++
        Map<String,Map<Integer,String>> ids=[:]
        Map eventCounts=[nonfinite_cells:nf]
        for(String name:['AHDC::track','AHDC::kftrack']) {
            Bank bank=present[name]
            Map stats=arm.track[name]
            Map<Integer,String> mapping=[:]
            ids[name]=mapping
            int rows=bank==null?0:bank.rows
            eventCounts[name=='AHDC::track'?'seed_rows':'kf_rows']=rows
            long badState=0,goodStateChi=0
            boolean duplicate=false
            if(bank!=null)stats.events_present++
            for(int r=0;r<rows;r++) {
                stats.rows++
                int invalid=0
                for(String field:STATE)if(!Double.isFinite(number(bank,field,r).doubleValue()))invalid++
                boolean chiBad=!Double.isFinite(number(bank,'chi2',r).doubleValue())
                double path=number(bank,'path',r).doubleValue()
                if(invalid>0){stats.rows_with_any_nonfinite_state++;badState++}
                else stats.rows_with_finite_state++
                if(invalid==6)stats.rows_with_all_six_nonfinite_state++
                if(chiBad)stats.rows_with_nonfinite_chi2++
                if(invalid==0&&!chiBad){stats.rows_with_finite_state_and_chi2++;goodStateChi++}
                if(invalid==0&&chiBad)stats.rows_with_finite_state_and_nonfinite_chi2++
                if(path==0.0d)stats.rows_with_path_zero++
                if(!Double.isFinite(path))stats.rows_with_nonfinite_path++
                int id=number(bank,'trackid',r).intValue()
                if(mapping.containsKey(id)) {
                    stats.duplicate_track_id_rows++;duplicate=true;mapping[id]='ambiguous_kf_id'
                }else mapping[id]=(invalid==0&&!chiBad?'finite_kf':'nonfinite_kf')
            }
            if(duplicate)stats.events_with_duplicate_track_ids++
            String prefix=name=='AHDC::track'?'seed':'kf'
            eventCounts[prefix+'_nonfinite_state_rows']=badState
            eventCounts[prefix+'_finite_state_and_chi2_rows']=goodStateChi
        }
        Map<Integer,String> kfIds=ids['AHDC::kftrack']
        Map<String,Map> hits=[:]
        Bank hit=present['AHDC::hits']
        int hitRows=hit==null?0:hit.rows
        eventCounts.hit_rows=hitRows
        long usableHits=0L
        for(int r=0;r<hitRows;r++) {
            int id=number(hit,'id',r).intValue(),sl=number(hit,'superlayer',r).intValue(),layer=number(hit,'layer',r).intValue(),wire=number(hit,'wire',r).intValue()
            String key=id+':'+sl+':'+layer+':'+wire
            require(!hits.containsKey(key),'Duplicate hit key in '+arm.label+' at ordinal '+ordinal+': '+key)
            int trackid=number(hit,'trackid',r).intValue()
            String association=trackid<0?'unassociated_negative_id':(kfIds.containsKey(trackid)?kfIds[trackid]:'no_kf_row_for_id')
            increment(arm.associations,association)
            if(association=='finite_kf')usableHits++
            String layerName='SL'+sl+'/L'+layer
            Map record=[key:key,id:id,superlayer:sl,layer:layer,wire:wire,layerName:layerName,trackid:trackid,association:association]
            for(String field:RESIDUALS) {
                double value=number(hit,field,r).doubleValue();record[field]=value
                addMoment(arm.moments,'all_hit_rows',field,layerName,value)
                if(association=='finite_kf')addMoment(arm.moments,'associated_unique_finite_kf',field,layerName,value)
            }
            hits[key]=record
        }
        eventCounts.associated_unique_finite_kf_hits=usableHits
        [counts:eventCounts,hits:hits]
    }
    static List metadata(Event event,Bank run,String label,long ordinal) {
        run.reset();require(event.hasBank(run.schema),'Missing RUN::config in '+label+' ordinal '+ordinal)
        event.read(run);require(run.rows==1,'RUN::config must have one row in '+label+' ordinal '+ordinal)
        [number(run,'run',0).longValue(),number(run,'event',0).longValue(),number(run,'timestamp',0).longValue(),event.eventTag,event.eventMask]
    }
    static Map publicArm(Map arm) {
        [events:arm.events,nonfinite_cells:arm.nonfinite_cells,events_with_nonfinite_cells:arm.events_with_nonfinite_cells,
         banks:arm.banks,track_counts:arm.track,hit_association_counts:arm.associations,
         floating_fields:arm.fields.collectEntries{k,v->[k,v.report()]},
         residual_statistics:arm.moments.collectEntries{k,v->[k,v.report()]}]
    }
    static void run(File nativeFile,File correctedFile,long expected,File out) {
        nativeFile=nativeFile.canonicalFile;correctedFile=correctedFile.canonicalFile;out=out.canonicalFile
        require(expected>0,'Expected event count must be positive')
        require(nativeFile.isFile()&&correctedFile.isFile(),'Both recooked input files must exist')
        require(nativeFile!=correctedFile,'Two distinct recook files are required')
        require(!out.exists(),'Refusing an existing comparison directory: '+out)
        require(out.mkdirs(),'Cannot create comparison directory '+out)
        long nativeSize=nativeFile.length(),correctedSize=correctedFile.length(),nativeTime=nativeFile.lastModified(),correctedTime=correctedFile.lastModified()
        HipoReader left=new HipoReader(),right=new HipoReader()
        BufferedWriter eventTable=null
        Map pairCounts=[:],pairMoments=emptyMoments(['common_hits/native','common_hits/corrected','common_hits/corrected_minus_native',
            'common_lost_eligible/native','common_gained_eligible/corrected','unmatched_eligible/native','unmatched_eligible/corrected'])
        for(String key:['native_only_hit_keys','corrected_only_hit_keys','common_hit_keys','common_keys_both_associated_finite_kf','common_keys_lost_finite_kf_association','common_keys_gained_finite_kf_association','common_keys_neither_associated_finite_kf'])pairCounts[key]=0L
        for(String field:RESIDUALS)for(String key:['paired','lost_eligible_residual','gained_eligible_residual','neither_eligible_residual','native_only_eligible_residual','corrected_only_eligible_residual'])pairCounts[field+'/'+key]=0L
        List<Map> examples=[]
        long ordinal=0L,begun=System.nanoTime()
        try {
            left.open(nativeFile.path);right.open(correctedFile.path)
            require(left.eventCount==expected&&right.eventCount==expected,'Event counts must both equal '+expected+'; native='+left.eventCount+' corrected='+right.eventCount)
            Map a=initializeArm(left,'native'),b=initializeArm(right,'corrected')
            require(a.definitions.keySet()==b.definitions.keySet(),'Selected detector bank dictionaries differ')
            for(String name:a.definitions.keySet())require(a.definitions[name].schema==b.definitions[name].schema,'Detector schema differs: '+name)
            require(left.schemaFactory.hasSchema('RUN::config')&&right.schemaFactory.hasSchema('RUN::config'),'RUN::config schema absent')
            Bank runA=new Bank(left.schemaFactory.getSchema('RUN::config')),runB=new Bank(right.schemaFactory.getSchema('RUN::config'))
            for(String f:['run','event','timestamp'])require(runA.schema.hasEntry(f)&&runB.schema.hasEntry(f),'Required metadata field absent: '+f)
            Event ea=new Event(),eb=new Event()
            File partial=new File(out,'event_comparison.tsv.gz.partial')
            eventTable=new BufferedWriter(new OutputStreamWriter(new GZIPOutputStream(new FileOutputStream(partial)), 'UTF-8'),1024*1024)
            List<String> eventFields=['seed_rows','kf_rows','seed_nonfinite_state_rows','kf_nonfinite_state_rows','seed_finite_state_and_chi2_rows','kf_finite_state_and_chi2_rows','hit_rows','associated_unique_finite_kf_hits','nonfinite_cells']
            row(eventTable,['ordinal_0based','event_1based','run','event','timestamp','tag','mask']+eventFields.collect{'native_'+it}+eventFields.collect{'corrected_'+it}+['common_hit_keys','native_only_hit_keys','corrected_only_hit_keys','paired_residual','paired_residual_LR'])
            while(ordinal<expected) {
                require(left.hasNext()&&right.hasNext(),'Unexpected end of input at ordinal '+ordinal)
                left.nextEvent(ea);right.nextEvent(eb)
                List ma=metadata(ea,runA,'native',ordinal),mb=metadata(eb,runB,'corrected',ordinal)
                require(ma==mb,'Ordered event metadata mismatch at ordinal '+ordinal+': native='+ma+' corrected='+mb)
                Map va=processArm(a,ea,ordinal,examples),vb=processArm(b,eb,ordinal,examples)
                long common=0L,leftOnly=0L,rightOnly=0L
                Map localPaired=[residual:0L,residual_LR:0L]
                for(Map.Entry entry:va.hits.entrySet()) {
                    String key=entry.key;Map ha=entry.value,hb=vb.hits[key]
                    if(hb==null) {
                        leftOnly++;increment(pairCounts,'native_only_hit_keys')
                        for(String field:RESIDUALS) {
                            double value=((Number)ha[field]).doubleValue()
                            if(ha.association=='finite_kf'&&Double.isFinite(value)) {
                                increment(pairCounts,field+'/native_only_eligible_residual')
                                addMoment(pairMoments,'unmatched_eligible/native',field,ha.layerName,value)
                            }
                        }
                        if(examples.size()<100)examples.add([ordinal_0based:ordinal,kind:'native_only_hit',hit_key:key])
                        continue
                    }
                    common++;increment(pairCounts,'common_hit_keys')
                    boolean ga=ha.association=='finite_kf',gb=hb.association=='finite_kf'
                    increment(pairCounts,ga&&gb?'common_keys_both_associated_finite_kf':ga?'common_keys_lost_finite_kf_association':gb?'common_keys_gained_finite_kf_association':'common_keys_neither_associated_finite_kf')
                    for(String field:RESIDUALS) {
                        double x=((Number)ha[field]).doubleValue(),y=((Number)hb[field]).doubleValue()
                        boolean usableA=ga&&Double.isFinite(x),usableB=gb&&Double.isFinite(y)
                        String classification=usableA&&usableB?'paired':usableA?'lost_eligible_residual':usableB?'gained_eligible_residual':'neither_eligible_residual'
                        increment(pairCounts,field+'/'+classification)
                        if(usableA&&!usableB)addMoment(pairMoments,'common_lost_eligible/native',field,ha.layerName,x)
                        if(usableB&&!usableA)addMoment(pairMoments,'common_gained_eligible/corrected',field,hb.layerName,y)
                        if(usableA&&usableB) {
                            localPaired[field]++
                            addMoment(pairMoments,'common_hits/native',field,ha.layerName,x)
                            addMoment(pairMoments,'common_hits/corrected',field,ha.layerName,y)
                            addMoment(pairMoments,'common_hits/corrected_minus_native',field,ha.layerName,y-x)
                        }
                    }
                }
                for(String key:vb.hits.keySet())if(!va.hits.containsKey(key)) {
                    rightOnly++;increment(pairCounts,'corrected_only_hit_keys')
                    Map hb=vb.hits[key]
                    for(String field:RESIDUALS) {
                        double value=((Number)hb[field]).doubleValue()
                        if(hb.association=='finite_kf'&&Double.isFinite(value)) {
                            increment(pairCounts,field+'/corrected_only_eligible_residual')
                            addMoment(pairMoments,'unmatched_eligible/corrected',field,hb.layerName,value)
                        }
                    }
                    if(examples.size()<100)examples.add([ordinal_0based:ordinal,kind:'corrected_only_hit',hit_key:key])
                }
                row(eventTable,[ordinal,ordinal+1L]+ma+eventFields.collect{va.counts[it]}+eventFields.collect{vb.counts[it]}+[common,leftOnly,rightOnly,localPaired.residual,localPaired.residual_LR])
                ordinal++
                if(ordinal%10000L==0L)println(String.format('PAIR COMPARISON %,d / %,d | %.1f s',ordinal,expected,(System.nanoTime()-begun)/1.0e9d))
            }
            require(!left.hasNext()&&!right.hasNext(),'Unexpected extra event after requested complete recooks')
            Map accounting=[:]
            for(String field:RESIDUALS) {
                long nativeEligible=((FiniteMoments)a.moments['associated_unique_finite_kf/'+field+'/ALL']).finite
                long correctedEligible=((FiniteMoments)b.moments['associated_unique_finite_kf/'+field+'/ALL']).finite
                long nativeAccounted=pairCounts[field+'/paired']+pairCounts[field+'/lost_eligible_residual']+pairCounts[field+'/native_only_eligible_residual']
                long correctedAccounted=pairCounts[field+'/paired']+pairCounts[field+'/gained_eligible_residual']+pairCounts[field+'/corrected_only_eligible_residual']
                require(nativeEligible==nativeAccounted&&correctedEligible==correctedAccounted,'Eligible hit accounting mismatch for '+field)
                accounting[field]=[native_total:nativeEligible,native_paired_lost_unmatched:nativeAccounted,corrected_total:correctedEligible,corrected_paired_gained_unmatched:correctedAccounted,pass:true]
            }
            require(nativeFile.length()==nativeSize&&nativeFile.lastModified()==nativeTime&&correctedFile.length()==correctedSize&&correctedFile.lastModified()==correctedTime,'Input file changed during comparison')
            eventTable.close();eventTable=null
            Files.move(partial.toPath(),new File(out,'event_comparison.tsv.gz').toPath(),StandardCopyOption.ATOMIC_MOVE)
            Map report=[status:'COMPLETE',events_compared:ordinal,expected_events:expected,
                input:[native:[path:nativeFile.path,bytes:nativeSize],corrected:[path:correctedFile.path,bytes:correctedSize]],
                metadata_verified:['ordered ordinal','RUN::config run','RUN::config event','RUN::config timestamp','event tag','event mask'],
                histogram:[minimum_mm:-10.0d,maximum_mm:10.0d,bin_width_mm:0.05d,bins:400,interval:'[-10,10); +10 belongs to overflow',global_statistics:'All finite values, including zero, underflow, and overflow; no range cut.'],
                association_definition:'Fresh same-event, same-arm unique AHDC::kftrack trackid; all six x,y,z,px,py,pz and chi2 finite. This is a diagnostic subset, not a new fit acceptance criterion.',
                pairing_definition:'Same current event ordinal and unique AHDC::hits (id,superlayer,layer,wire); track IDs are never matched between arms. Each residual field is paired only when both same-hit entries have a unique finite KF association and that field is finite in both arms.',
                unmatched_definition:'Native-only/corrected-only keys have no counterpart. Lost/gained eligible residual counts refer to common keys; both are separate from unmatched keys.',
                raw_banks_excluded:RAW.toList().sort(),schemas:a.definitions.collectEntries{k,v->[k,v.schema]},
                native:publicArm(a),corrected:publicArm(b),pair_counts:pairCounts,eligible_residual_accounting:accounting,
                paired_residual_statistics:pairMoments.collectEntries{k,v->[k,v.report()]},examples:examples,example_limit:100,
                elapsed_seconds:(System.nanoTime()-begun)/1.0e9d]
            new File(out,'floating_fields.tsv').withWriter('UTF-8'){w->
                row(w,['arm','bank_field','rows','finite_zero','finite_nonzero','nan','positive_infinity','negative_infinity'])
                for(Map arm:[a,b])arm.fields.each{k,v->Map fs=v.report();row(w,[arm.label,k]+['rows','finite_zero','finite_nonzero','nan','positive_infinity','negative_infinity'].collect{fs[it]})}
            }
            new File(out,'residual_statistics.tsv').withWriter('UTF-8'){w->
                List fields=['seen','finite','finite_zero','nan','positive_infinity','negative_infinity','mean','rms','population_stddev','sample_stddev','minimum','maximum','histogram_underflow','histogram_overflow']
                row(w,['arm_or_pair','scope_field_layer']+fields)
                for(Map item:[[label:'native',stats:a.moments],[label:'corrected',stats:b.moments],[label:'paired',stats:pairMoments]])item.stats.each{k,v->Map fs=v.report();row(w,[item.label,k]+fields.collect{fs[it]})}
            }
            new File(out,'track_counts.tsv').withWriter('UTF-8'){w->
                row(w,['arm','bank','metric','count'])
                for(Map arm:[a,b])arm.track.each{bank,metrics->metrics.each{metric,count->row(w,[arm.label,bank,metric,count])}}
            }
            new File(out,'pair_counts.tsv').withWriter('UTF-8'){w->row(w,['metric','count']);pairCounts.each{k,v->row(w,[k,v])}}
            writeJson(new File(out,'comparison.json'),report)
            new File(out,'COMPLETE').setText('COMPLETE: '+ordinal+' ordered event pairs; all event counts and metadata agree.\n','UTF-8')
            println('COMPARISON COMPLETE | '+ordinal+' events | '+new File(out,'comparison.json').path)
        }catch(Throwable failure) {
            writeJson(new File(out,'FAILED.json'),[status:'FAILED',events_completed:ordinal,error:failure.toString()])
            throw failure
        }finally {
            eventTable?.close();left.close();right.close()
        }
    }
}

if(args.length!=4)throw new IllegalArgumentException('Usage: CompareRecooks.groovy native.hipo corrected.hipo expected_event_count output_directory')
RecookPairComparison.run(new File(args[0]),new File(args[1]),Long.parseLong(args[2]),new File(args[3]))
